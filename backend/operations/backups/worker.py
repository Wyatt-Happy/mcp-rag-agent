"""One source process owns capture/transfer; persisted state survives redelivery."""
from contextlib import contextmanager
from datetime import timedelta
import errno
import os
import shutil
import stat
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from operations.models import BackupAttempt, BackupConfiguration
from .configuration import binding, control_event
from .local import _existing, _trusted_path
from .scheduling import checkpoint
from .sealing import _read_descriptor, seal_generation
from .transfers import transfer_generation
from .transport import BackupUnavailable


def _cancelled_intermediates(attempt):
    """Remove only proven owned plaintext/intermediate captures, never seals."""
    root = _trusted_path(settings.MCP_RAG_BACKUP_ROOT)
    backup_id = str(attempt.backup_id)
    capture = root / backup_id
    if capture.exists():
        _trusted_path(capture / 'manifest.json')
        if not capture.is_relative_to(root):
            raise BackupUnavailable('source_path_forbidden')
        _existing(capture, backup_id, attempt.source_id)
        shutil.rmtree(capture)
    staging = root / ('.seal-' + backup_id)
    if staging.exists():
        _trusted_path(staging)
        members = list(staging.iterdir())
        if any(item.name not in {'.inventory.json', 'manifest.json'} for item in members):
            raise BackupUnavailable('sealed_identity_conflict')
        for member in members:
            data, _ = _read_descriptor(member)
            if data.get('backup_id') != backup_id or data.get('source_id') != attempt.source_id:
                raise BackupUnavailable('sealed_identity_conflict')
        if not staging.is_relative_to(root):
            raise BackupUnavailable('source_path_forbidden')
        shutil.rmtree(staging)


@contextmanager
def source_lock():
    root = _trusted_path(settings.MCP_RAG_BACKUP_ROOT)
    descriptor = os.open(root / '.optional-backup.lock', os.O_CREAT | os.O_RDWR
                         | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise BackupUnavailable('source_lock_invalid')
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise BackupUnavailable('source_busy' if error.errno in {
                errno.EACCES, errno.EAGAIN} else 'source_lock_unavailable') from None
        yield
    finally:
        os.close(descriptor)


def _claim(attempt_id):
    if getattr(settings, 'MCP_RAG_RECOVERY_LOCK', False):
        return None
    with transaction.atomic():
        row = BackupConfiguration.objects.select_for_update().get(pk=1)
        attempt = BackupAttempt.objects.select_for_update().get(pk=attempt_id)
        if attempt.status not in {'queued', 'running', 'stopping', 'local_verified'}:
            return None
        if (not row.enabled or attempt.cancel_requested
                or row.revision != attempt.configuration_revision):
            attempt.status, attempt.finished_at = 'cancelled', timezone.now()
            attempt.error_code = 'backup_cancelled'
            attempt.save(update_fields=['status', 'finished_at', 'error_code'])
            if row.current_attempt_id == attempt.pk:
                row.current_attempt_id = None
                row.save(update_fields=['current_attempt_id', 'updated_at'])
            return None
        if attempt.retry_at and attempt.retry_at > timezone.now():
            return None
        source, runtime, profile, checksum = binding(row)
        if checksum != attempt.configuration_sha256:
            raise BackupUnavailable('configuration_changed')
        attempt.status, attempt.claim_token = 'running', uuid.uuid4()
        attempt.started_at = attempt.started_at or timezone.now()
        attempt.retry_at = None
        attempt.save(update_fields=['status', 'claim_token', 'started_at', 'retry_at'])
        parent = BackupAttempt.objects.filter(configuration=row, status='remote_committed',
            source_id=attempt.source_id, target_sha256=attempt.target_sha256).order_by('-finished_at').first()
        return attempt, profile, row.target_root, str(parent.backup_id) if parent else None


def _local_verified(attempt, metadata):
    with transaction.atomic():
        row = BackupConfiguration.objects.select_for_update().get(pk=1)
        current = BackupAttempt.objects.select_for_update().get(pk=attempt.pk)
        if current.claim_token != attempt.claim_token:
            raise BackupUnavailable('backup_cancelled')
        if current.manifest_sha256 and current.manifest_sha256 != metadata['sha256']:
            raise BackupUnavailable('sealed_identity_conflict')
        current.manifest_sha256 = metadata['sha256']
        current.checkpoint = 'local_verified'
        current.save(update_fields=['manifest_sha256', 'checkpoint'])
        row.last_local_at = timezone.now()
        row.save(update_fields=['last_local_at', 'updated_at'])
        control_event(row, None, 'local_verified', {'attempt_id': str(attempt.pk),
            'backup_id': str(attempt.backup_id), 'manifest_sha256': metadata['sha256']})


def _finish(attempt, receipt):
    point = parse_datetime(receipt['recovery_point_at'])
    if point is None or not timezone.is_aware(point):
        raise BackupUnavailable('transport_response_invalid')
    with transaction.atomic():
        row = BackupConfiguration.objects.select_for_update().get(pk=1)
        current = BackupAttempt.objects.select_for_update().get(pk=attempt.pk)
        if current.claim_token != attempt.claim_token or current.checkpoint != 'atomic_commit':
            raise BackupUnavailable('backup_cancelled')
        current.status, current.finished_at = 'remote_committed', timezone.now()
        current.error_code, current.retry_at = '', None
        current.save(update_fields=['status', 'finished_at', 'error_code', 'retry_at'])
        if row.current_attempt_id == current.pk:
            row.current_attempt_id = None
        row.last_remote_at = current.finished_at
        if row.last_remote_recovery_point_at is None or point > row.last_remote_recovery_point_at:
            row.last_remote_recovery_point_at = point
        row.last_failure_code = ''
        row.save(update_fields=['current_attempt_id', 'last_remote_at',
            'last_remote_recovery_point_at', 'last_failure_code', 'updated_at'])
        control_event(row, None, 'remote_committed', {'attempt_id': str(attempt.pk),
            'backup_id': str(attempt.backup_id), 'manifest_sha256': current.manifest_sha256,
            'recovery_point_at': receipt['recovery_point_at'], 'restore_verified': False})


def _failed(attempt_id, token, code):
    with transaction.atomic():
        row = BackupConfiguration.objects.select_for_update().get(pk=1)
        attempt = BackupAttempt.objects.select_for_update().get(pk=attempt_id)
        if attempt.status not in {'queued', 'running', 'stopping', 'local_verified'}:
            return
        if token is not None and attempt.claim_token != token:
            return
        cancelled = (not row.enabled or attempt.cancel_requested
                     or row.revision != attempt.configuration_revision
                     or code in {'backup_cancelled', 'configuration_changed'})
        attempt.failure_count += 1
        if cancelled:
            attempt.status, attempt.finished_at = 'cancelled', timezone.now()
        else:
            # Retry the same durable ID and frozen contents. A disconnected
            # target never causes another full capture every scheduler tick.
            attempt.status = 'local_verified' if attempt.manifest_sha256 else 'queued'
            delay = min(3600, 60 * 2 ** min(attempt.failure_count - 1, 6))
            attempt.retry_at = timezone.now() + timedelta(seconds=delay)
        attempt.error_code = code
        attempt.save(update_fields=['status', 'finished_at', 'failure_count', 'retry_at', 'error_code'])
        row.last_failure_code = code
        if cancelled and row.current_attempt_id == attempt.pk:
            row.current_attempt_id = None
        row.save(update_fields=['last_failure_code', 'current_attempt_id', 'updated_at'])
        control_event(row, None, 'cancelled' if cancelled else 'failed',
            {'attempt_id': str(attempt.pk), 'code': code,
             'atomic_commit_outcome': 'unknown' if attempt.checkpoint == 'atomic_commit' else 'not_entered'})
    if cancelled:
        try:
            _cancelled_intermediates(attempt)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            # Keep uncertain bytes and an audit instead of broad cleanup.
            control_event(row, None, 'cleanup_failed', {'attempt_id': str(attempt.pk),
                'code': 'backup_intermediate_cleanup_failed'})


def run_backup_attempt(attempt_id):
    token = None
    try:
        with source_lock():
            claimed = _claim(attempt_id)
            if claimed is None:
                cancelled = BackupAttempt.objects.filter(pk=attempt_id, status='cancelled').first()
                if cancelled:
                    _cancelled_intermediates(cancelled)
                return {'status': 'not_started'}
            attempt, profile, target, parent = claimed
            token = attempt.claim_token
            check = lambda name: checkpoint(attempt.pk, token, name)
            check('capturing')
            descriptor, metadata = seal_generation(backup_id=str(attempt.backup_id),
                configuration_sha256=attempt.configuration_sha256, parent_id=parent,
                checkpoint=lambda: check('sealing'))
            _local_verified(attempt, metadata)
            check('local_verified')
            receipt = transfer_generation(profile, target, descriptor, metadata, check)
            _finish(attempt, receipt)
            return {'status': 'remote_committed', 'backup_id': str(attempt.backup_id)}
    except BackupUnavailable as error:
        if error.code == 'source_busy':
            return {'status': 'busy'}
        _failed(attempt_id, token, error.code)
        return {'status': 'not_committed', 'code': error.code}
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        _failed(attempt_id, token, 'backup_execution_failed')
        return {'status': 'not_committed', 'code': 'backup_execution_failed'}
