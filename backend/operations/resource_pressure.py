"""Persistent admission holds shared by controlled reports and real collection."""
import hashlib
import json
import re
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, transaction
from django.utils import timezone

from identity.administration import current_administrator
from .models import ResourcePressure, ResourcePressureEvent


_ACTIONS = {'upload', 'upload_write', 'parse', 'rebuild_create', 'rebuild', 'screening', 'publish', 'generate'}


class ResourcePressureError(RuntimeError):
    def __init__(self, code='resource_pressure_unavailable'):
        self.code = code
        super().__init__(code)


def pressure_enabled():
    return (not getattr(settings, 'LOCAL_MODE', False)
            or getattr(settings, 'MCP_RAG_RESOURCE_PRESSURE_ENABLED', False))


def _label(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', value) is not None


def _configuration():
    config = getattr(settings, 'MCP_RAG_RESOURCE_PRESSURE_CONFIG', {})
    try:
        if (not isinstance(config, dict) or set(config) != {
                'hosts', 'actions', 'freshness_seconds', 'max_gap_seconds', 'health_limits'}
                or type(config['freshness_seconds']) is not int
                or not 1 <= config['freshness_seconds'] <= 3600
                or type(config['max_gap_seconds']) is not int
                or not 1 <= config['max_gap_seconds'] <= config['freshness_seconds']
                or not isinstance(config['hosts'], dict) or not 1 <= len(config['hosts']) <= 32
                or not isinstance(config['actions'], dict) or set(config['actions']) != _ACTIONS
                or not isinstance(config['health_limits'], dict)
                or set(config['health_limits']) - {'replication_lag_seconds', 'queued_tasks'}):
            raise ValueError
        for host_id, host in config['hosts'].items():
            if (not _label(host_id) or not isinstance(host, dict)
                    or set(host) not in ({'generation', 'disks', 'memory_basis'},
                                        {'generation', 'disks', 'memory_basis', 'collector_sha256'})
                    or not _label(host['generation']) or not _label(host['memory_basis'])
                    or not isinstance(host['disks'], list) or not 1 <= len(host['disks']) <= 16
                    or any(not _label(disk) for disk in host['disks'])
                    or len(set(host['disks'])) != len(host['disks'])):
                raise ValueError
            if ('collector_sha256' in host and (not isinstance(host['collector_sha256'], str)
                    or re.fullmatch(r'[0-9a-f]{64}', host['collector_sha256']) is None)):
                raise ValueError
        for hosts in config['actions'].values():
            if (not isinstance(hosts, list) or not hosts or len(hosts) > 8
                    or any(not _label(host) or host not in config['hosts'] for host in hosts)
                    or len(set(hosts)) != len(hosts)):
                raise ValueError
        for health in config['health_limits'].values():
            if (not isinstance(health, dict) or set(health) != {'source', 'maximum'}
                    or not _label(health['source']) or type(health['maximum']) is not int
                    or not 0 <= health['maximum'] <= 2**63 - 1):
                raise ValueError
        # Copy before use: in-process settings mutations cannot alter a live check.
        encoded = json.dumps(config, sort_keys=True, separators=(',', ':'), allow_nan=False)
        return json.loads(encoded), hashlib.sha256(encoded.encode()).hexdigest()
    except (ValueError, TypeError, RecursionError):
        raise ResourcePressureError from None


def _moment(value):
    try:
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError
        moment = datetime.fromisoformat(value)
        if moment.utcoffset() != timedelta(0):
            raise ValueError
        return moment
    except (ValueError, TypeError):
        raise ResourcePressureError('resource_sample_invalid') from None


def _operator(actor):
    if not isinstance(actor, get_user_model()):
        raise PermissionError('Current resource operator required')
    operator = get_user_model().objects.select_for_update().filter(pk=actor.pk, is_active=True).first()
    if operator is None or current_administrator(actor) is None:
        raise PermissionError('Current resource operator required')
    return operator


def _usage(metric, available_field):
    if (not isinstance(metric, dict) or set(metric) != {'total_bytes', available_field}
            or type(metric['total_bytes']) is not int or type(metric[available_field]) is not int
            or not 0 <= metric[available_field] <= metric['total_bytes'] <= 2**63 - 1
            or metric['total_bytes'] == 0):
        raise ResourcePressureError('resource_sample_invalid')
    # Integer arithmetic preserves inclusive 80/90/95 boundaries without floats.
    return 100 * (metric['total_bytes'] - metric[available_field]), metric['total_bytes']


def _measurements(sample, host):
    if (not isinstance(sample['disks'], dict) or set(sample['disks']) != set(host['disks'])
            or not isinstance(sample['memory'], dict)
            or set(sample['memory']) != {'basis', 'total_bytes', 'available_bytes'}
            or sample['memory']['basis'] != host['memory_basis']):
        raise ResourcePressureError('resource_sample_invalid')
    disks = [_usage(value, 'free_bytes') for value in sample['disks'].values()]
    memory = _usage({key: value for key, value in sample['memory'].items() if key != 'basis'}, 'available_bytes')
    measurements = [*disks, memory]
    level = (95 if any(used >= 95 * total for used, total in disks)
             else 90 if any(used >= 90 * total for used, total in measurements)
             else 80 if any(used >= 80 * total for used, total in measurements) else 0)
    return level, all(used < 75 * total for used, total in measurements)


def _healthy(sample, config, now):
    evidence = sample.get('health')
    if (not isinstance(evidence, dict)
            or set(evidence) - {'replication_lag_seconds', 'queued_tasks'}):
        raise ResourcePressureError('resource_sample_invalid')
    for item in evidence.values():
        if (not isinstance(item, dict) or set(item) != {'source', 'observed_at', 'value'}
                or not _label(item['source']) or type(item['value']) is not int
                or not 0 <= item['value'] <= 2**63 - 1):
            raise ResourcePressureError('resource_sample_invalid')
        _moment(item['observed_at'])
    if not evidence or set(config['health_limits']) != set(evidence):
        return False
    for name, item in evidence.items():
        limit = config['health_limits'][name]
        if (not isinstance(item, dict) or set(item) != {'source', 'observed_at', 'value'}
                or item['source'] != limit['source'] or type(item['value']) is not int
                or not 0 <= item['value'] <= limit['maximum']):
            return False
        moment = _moment(item['observed_at'])
        if not -5 <= (now - moment).total_seconds() <= config['freshness_seconds']:
            return False
    return True


@transaction.atomic
def record_resource_pressure(actor, sample):
    operator = _operator(actor)
    config, fingerprint = _configuration()
    return _record_resource_pressure(sample, config=config, fingerprint=fingerprint, operator=operator)


def _collector_evidence(sample, host, service_account):
    """Bound hosts accept only the controlled sampler, never imported JSON."""
    binding = host.get('collector_sha256')
    evidence = sample.get('collector')
    if binding is None:
        if evidence is not None or service_account is not None or 'cpu' in sample:
            raise ResourcePressureError('resource_sample_invalid')
        return
    expected = {'configuration_sha256'} if sample['error'] else {
        'configuration_sha256', 'machine_id', 'boot_id', 'cgroup_id'}
    if (service_account is None or not isinstance(evidence, dict) or set(evidence) != expected
            or evidence['configuration_sha256'] != binding):
        raise ResourcePressureError('resource_sample_invalid')
    if sample['error']:
        return
    if (not isinstance(evidence['machine_id'], str)
            or re.fullmatch(r'[0-9a-f]{32}', evidence['machine_id']) is None
            or not isinstance(evidence['boot_id'], str)
            or re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', evidence['boot_id']) is None
            or not isinstance(evidence['cgroup_id'], str)
            or re.fullmatch(r'[0-9]+:[0-9]+', evidence['cgroup_id']) is None
            or len(evidence['cgroup_id']) > 128):
        raise ResourcePressureError('resource_sample_invalid')
    cpu = sample.get('cpu')
    if (not isinstance(cpu, dict) or set(cpu) != {
            'basis', 'used_ticks', 'total_ticks', 'window_milliseconds'}
            or cpu['basis'] != 'linux-proc-stat-delta-v1'
            or any(type(cpu[key]) is not int for key in (
                'used_ticks', 'total_ticks', 'window_milliseconds'))
            or not 0 <= cpu['used_ticks'] <= cpu['total_ticks'] <= 2**63 - 1
            or cpu['total_ticks'] == 0 or not 1 <= cpu['window_milliseconds'] <= 3000):
        raise ResourcePressureError('resource_sample_invalid')


def _record_resource_pressure(sample, *, config, fingerprint, operator=None, service_account=None):
    """Lock-held persistence core; callers own human or machine admission."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('Resource pressure sampling requires a transaction')
    if (operator is None) == (service_account is None):
        raise PermissionError('One resource sampling identity required')
    fields = {'host_id', 'generation', 'sequence', 'observed_at', 'error'}
    if (not isinstance(sample, dict) or not fields <= set(sample)
            or set(sample) - (fields | {'disks', 'memory', 'health', 'collector', 'cpu'})
            or not _label(sample['host_id']) or sample['host_id'] not in config['hosts']
            or type(sample['sequence']) is not int or not 1 <= sample['sequence'] <= 2**63 - 1):
        raise ResourcePressureError('resource_sample_invalid')
    try:
        encoded = json.dumps(sample, allow_nan=False)
        if len(encoded.encode()) > 65536:
            raise ValueError
        sample = json.loads(encoded)
    except (ValueError, TypeError, RecursionError):
        raise ResourcePressureError('resource_sample_invalid') from None
    host = config['hosts'][sample['host_id']]
    now, observed = timezone.now(), _moment(sample['observed_at'])
    extra = {'collector'} if 'collector_sha256' in host else set()
    if (sample['generation'] != host['generation']
            or not -5 <= (now - observed).total_seconds() <= config['freshness_seconds']
            or not isinstance(sample['error'], str) or sample['error'] not in {'', 'collection_failed'}
            or set(sample) != (fields | extra if sample['error'] else fields | extra
                              | {'disks', 'memory', 'health'} | ({'cpu'} if extra else set()))):
        raise ResourcePressureError('resource_sample_invalid')
    _collector_evidence(sample, host, service_account)
    level, low = (80, False) if sample['error'] else _measurements(sample, host)
    healthy = not sample['error'] and _healthy(sample, config, now)
    pressure, created = ResourcePressure.objects.select_for_update().get_or_create(
        host_id=sample['host_id'], defaults={
            'generation': sample['generation'], 'sequence': sample['sequence'],
            'observed_at': observed, 'received_at': now, 'configuration_sha256': fingerprint})
    before = pressure.hold_level if not created else 0
    continuous = False
    if not created:
        if pressure.generation == sample['generation'] and sample['sequence'] <= pressure.sequence:
            raise ResourcePressureError('resource_sample_out_of_order')
        if observed <= pressure.observed_at:
            raise ResourcePressureError('resource_sample_out_of_order')
        continuous = (pressure.sample_ok and pressure.configuration_sha256 == fingerprint
                      and pressure.generation == sample['generation']
                      and sample['sequence'] == pressure.sequence + 1
                      and (observed - pressure.observed_at).total_seconds() <= config['max_gap_seconds']
                      and (now - pressure.received_at).total_seconds() <= config['max_gap_seconds'])
        if continuous and not sample['error']:
            continuous = (pressure.sample['memory']['total_bytes'] == sample['memory']['total_bytes']
                and all(pressure.sample['disks'][disk]['total_bytes'] == sample['disks'][disk]['total_bytes']
                        for disk in host['disks'])
                and pressure.sample.get('collector') == sample.get('collector'))
        if not continuous:
            before = max(before, 80)
    pressure.low_since = (pressure.low_since if continuous and pressure.low_since else max(now, observed)) if low and healthy else None
    pressure.hold_level = max(before, level)
    pressure.generation = sample['generation']
    pressure.sequence = sample['sequence']
    pressure.revision = 1 if created else pressure.revision + 1
    pressure.observed_at, pressure.received_at = observed, now
    pressure.configuration_sha256 = fingerprint
    pressure.sample, pressure.sample_ok = sample, not bool(sample['error'])
    pressure.save()
    # A restart or a past spike leaves a hold. Clear it here once the evidence
    # a manual resume requires holds for every configured resource.
    auto_resumed = False
    if pressure.hold_level > level and low and healthy:
        related = list(ResourcePressure.objects.select_for_update().filter(
            host_id__in=config['hosts']).order_by('host_id'))
        if _resume_evidence(related, config, fingerprint, now):
            pressure.hold_level, auto_resumed = level, True
            pressure.save(update_fields=['hold_level'])
    details = {'before': before, 'after': pressure.hold_level, 'configuration_sha256': fingerprint,
        'sample': sample, 'freshness_seconds': config['freshness_seconds'],
        'max_gap_seconds': config['max_gap_seconds'], 'auto_resumed': auto_resumed}
    if service_account is not None:
        details['service_account_revision'] = service_account.revision
        details['credential_revision'] = service_account.credential_revision
    ResourcePressureEvent.objects.create(pressure=pressure, actor=operator, service_account=service_account,
        revision=pressure.revision, action='sample', details=details)
    return pressure


def _current(pressure, config, fingerprint, now):
    return (pressure.sample_ok and pressure.configuration_sha256 == fingerprint
            and pressure.generation == config['hosts'][pressure.host_id]['generation']
            and -5 <= (now - pressure.observed_at).total_seconds() <= config['freshness_seconds']
            and 0 <= (now - pressure.received_at).total_seconds() <= config['freshness_seconds'])


def _resume_evidence(pressures, config, fingerprint, now):
    """Every configured resource is current, healthy and low for five minutes."""
    return len(pressures) == len(config['hosts']) and not any(
        not _current(row, config, fingerprint, now) or row.low_since is None
        or (now - row.observed_at).total_seconds() > config['max_gap_seconds']
        or (now - row.received_at).total_seconds() > config['max_gap_seconds']
        or (row.observed_at - row.low_since).total_seconds() < 300
        or (now - row.low_since).total_seconds() < 300
        or not _measurements(row.sample, config['hosts'][row.host_id])[1]
        or not _healthy(row.sample, config, now) for row in pressures)


@transaction.atomic
def resume_resource_pressure(actor, host_id, expected_revision, reason, *, require_evidence=True):
    """Release a hold. The workspace administrator may skip the five-minute low-pressure
    evidence (require_evidence=False); every release is audited with its reason."""
    operator = _operator(actor)
    config, fingerprint = _configuration()
    if (not _label(host_id) or host_id not in config['hosts']
            or type(expected_revision) is not int or expected_revision < 1
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ResourcePressureError('resource_resume_invalid')
    # Conservatively validate all configured resources together. One healthy
    # volume/host cannot release work while a related deployment resource is hot.
    pressures = list(ResourcePressure.objects.select_for_update().filter(
        host_id__in=config['hosts']).order_by('host_id'))
    pressure = next((row for row in pressures if row.host_id == host_id), None)
    if pressure is None or pressure.revision != expected_revision:
        raise ResourcePressureError('resource_pressure_changed')
    now = timezone.now()
    if require_evidence and not _resume_evidence(pressures, config, fingerprint, now):
        raise ResourcePressureError('resource_resume_evidence_insufficient')
    before = pressure.hold_level
    pressure.hold_level = 0
    pressure.revision += 1
    pressure.save(update_fields=['hold_level', 'revision'])
    ResourcePressureEvent.objects.create(pressure=pressure, actor=operator,
        revision=pressure.revision, action='resume', details={
            'before': before, 'after': 0, 'reason': reason.strip(),
            'configuration_sha256': fingerprint, 'sequence': pressure.sequence,
            'sample': pressure.sample, 'health_limits': config['health_limits'],
            'low_since': pressure.low_since.isoformat() if pressure.low_since else None,
            'administrator_release': not require_evidence,
            'related_resources': [{'host_id': row.host_id, 'revision': row.revision,
                'sequence': row.sequence, 'sample': row.sample,
                'low_since': row.low_since.isoformat() if row.low_since else None} for row in pressures]})
    return pressure


def require_resource_capacity(action):
    if not pressure_enabled():
        return
    with transaction.atomic():
        _require_resource_capacity(action)


def _require_resource_capacity(action):
    config, fingerprint = _configuration()
    if action not in _ACTIONS:
        raise ResourcePressureError
    hosts = config['actions'][action]
    try:
        # A point-in-time admission reads the latest committed sample. Locking
        # here held the row for the caller's whole transaction (a publish that
        # embeds every chunk), so the collector could not refresh it.
        pressures = list(ResourcePressure.objects.filter(
            host_id__in=hosts).order_by('host_id'))
        now = timezone.now()
        if len(pressures) != len(hosts) or any(not _current(row, config, fingerprint, now) for row in pressures):
            raise ResourcePressureError
        # No verified physical-space reservation exists for in-flight uploads.
        # Keep their checkpoint, but stop additional bytes at 90%, not 95%.
        threshold = 95 if action == 'publish' else 90 if action in {'upload', 'upload_write', 'rebuild_create', 'generate'} else 80
        if any(row.hold_level >= threshold for row in pressures):
            raise ResourcePressureError('resource_pressure_paused')
    except DatabaseError:
        raise ResourcePressureError from None


def resource_pause_reason(action):
    """Safe public reason only; never expose deployment hosts or measurements."""
    try:
        require_resource_capacity(action)
    except ResourcePressureError as error:
        return error.code
    return ''
