"""Durable UTC intervals and disable fencing; broker delivery is only a hint."""
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from identity.administration_views import require_workspace_administrator
from knowledge_bases.services import Conflict
from operations.models import BackupAttempt, BackupConfiguration
from .configuration import (INTERVAL_SECONDS, binding, configuration_projection,
                            control_event, locked_configuration, reason_value)
from .probes import inspect_configuration
from .transport import BackupUnavailable, digest


ACTIVE = ('queued', 'running', 'stopping', 'local_verified')


def target_identity(profile, root):
    return digest({name: profile[name] for name in ('host', 'port', 'username', 'host_key_sha256')}
                  | {'target_root': root})


def fence_attempts(row):
    now = timezone.now()
    attempts = BackupAttempt.objects.select_for_update().filter(configuration=row, status__in=ACTIVE)
    for attempt in attempts:
        attempt.cancel_requested = True
        if attempt.status in {'queued', 'local_verified'}:
            attempt.status, attempt.finished_at = 'cancelled', now
            if row.current_attempt_id == attempt.pk:
                row.current_attempt_id = None
        else:
            attempt.status = 'stopping'
        attempt.save(update_fields=['cancel_requested', 'status', 'finished_at'])


def set_enabled(actor, payload):
    if type(payload['enabled']) is not bool:
        raise ValueError('Boolean backup switch required')
    reason = reason_value(payload['reason'])
    with transaction.atomic():
        previous = locked_configuration(actor, payload['expected_revision'])
    probe = inspect_configuration(previous) if payload['enabled'] else None
    with transaction.atomic():
        row = locked_configuration(actor, payload['expected_revision'])
        if (row.profile_id, row.target_root) != (previous.profile_id, previous.target_root):
            raise Conflict('Backup configuration changed')
        if probe:
            if probe['status'] != 'passed':
                raise BackupUnavailable(probe['code'])
            if binding(row)[3] != probe['configuration_sha256']:
                raise Conflict('Backup source changed')
            row.probe = probe
            row.probe_configuration_revision = row.revision
        if row.enabled != payload['enabled']:
            before = row.enabled
            row.enabled = payload['enabled']
            row.revision += 1
            if row.enabled:
                row.probe_configuration_revision = row.revision
                now = timezone.now()
                if row.schedule_anchor is None:
                    row.schedule_anchor = now
                # Preserve the UTC anchor. A missed interval coalesces once.
                row.next_due_at = row.next_due_at or row.schedule_anchor
                row.last_failure_code = ''
            else:
                row.probe, row.probe_configuration_revision = {}, None
                fence_attempts(row)
            row.save()
            control_event(row, actor, 'enabled' if row.enabled else 'disabled',
                {'enabled_before': before, 'enabled_after': row.enabled, 'reason': reason})
        elif probe:
            row.save(update_fields=['probe', 'probe_configuration_revision', 'updated_at'])
        require_workspace_administrator(actor)
    return configuration_projection(row)


def reconcile_schedule(*, now=None):
    """Return at most one durable due ID; duplicate delivery cannot create jobs."""
    now = now or timezone.now()
    if getattr(settings, 'MCP_RAG_RECOVERY_LOCK', False):
        return None
    with transaction.atomic():
        row = BackupConfiguration.objects.select_for_update().filter(pk=1).first()
        if row is None or not row.enabled:
            return None
        active = BackupAttempt.objects.select_for_update().filter(configuration=row, status__in=ACTIVE).first()
        if active:
            if row.current_attempt_id != active.pk:
                row.current_attempt_id = active.pk
                row.save(update_fields=['current_attempt_id', 'updated_at'])
            return active.pk if not active.retry_at or active.retry_at <= now else None
        if not row.next_due_at or row.next_due_at > now:
            return None
        try:
            source, _, profile, checksum = binding(row)
            if (row.probe_configuration_revision != row.revision or not row.probe
                    or row.probe.get('status') != 'passed'
                    or row.probe.get('configuration_sha256') != checksum):
                raise BackupUnavailable('probe_required')
        except (BackupUnavailable, ValueError) as error:
            row.last_failure_code = getattr(error, 'code', 'source_unavailable')
            row.save(update_fields=['last_failure_code', 'updated_at'])
            return None
        elapsed = max(0, int((now - row.next_due_at).total_seconds()))
        due = row.next_due_at + timedelta(seconds=elapsed // INTERVAL_SECONDS * INTERVAL_SECONDS)
        attempt = BackupAttempt.objects.create(configuration=row,
            configuration_revision=row.revision, configuration_sha256=checksum,
            target_sha256=target_identity(profile, row.target_root),
            source_id=source['source_id'], due_at=due)
        row.current_attempt_id = attempt.pk
        row.next_due_at = due + timedelta(seconds=INTERVAL_SECONDS)
        row.save(update_fields=['current_attempt_id', 'next_due_at', 'updated_at'])
        control_event(row, None, 'scheduled', {'attempt_id': str(attempt.pk),
            'due_at': due.isoformat(), 'coalesced_intervals': elapsed // INTERVAL_SECONDS})
        return attempt.pk


def checkpoint(attempt_id, token, name):
    if getattr(settings, 'MCP_RAG_RECOVERY_LOCK', False):
        raise BackupUnavailable('recovery_in_progress')
    with transaction.atomic():
        row = BackupConfiguration.objects.select_for_update().get(pk=1)
        attempt = BackupAttempt.objects.select_for_update().get(pk=attempt_id)
        if (attempt.claim_token != token or attempt.status not in {'running', 'stopping'}
                or not row.enabled or row.revision != attempt.configuration_revision
                or attempt.cancel_requested):
            raise BackupUnavailable('backup_cancelled')
        if binding(row)[3] != attempt.configuration_sha256:
            raise BackupUnavailable('configuration_changed')
        attempt.checkpoint = name
        attempt.save(update_fields=['checkpoint'])
