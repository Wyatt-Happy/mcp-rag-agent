"""Existing worker notifications; durable operations retain their own truth."""
from celery import shared_task

from .backups.scheduling import reconcile_schedule
from .backups.worker import run_backup_attempt


@shared_task(name='operations.run_backup_attempt', ignore_result=True)
def backup_attempt(attempt_id):
    return run_backup_attempt(attempt_id)


@shared_task(name='operations.reconcile_backups', ignore_result=True)
def reconcile_backups():
    attempt_id = reconcile_schedule()
    if attempt_id is not None:
        backup_attempt.delay(str(attempt_id))
    return {'queued': attempt_id is not None}


@shared_task(name='operations.collect_resource_pressure', ignore_result=True,
             soft_time_limit=5, time_limit=8)
def collect_resource_pressure():
    from .resource_pressure_sampling import collect_resource_pressure as collect
    from .resource_pressure import ResourcePressureError
    pressure = collect()
    if not pressure.sample_ok:
        raise ResourcePressureError('resource_collection_failed')
    return {'sample_ok': pressure.sample_ok, 'revision': pressure.revision,
            'hold_level': pressure.hold_level}
