"""本地/灾备可运行的一次性入库 worker；生产可由 Celery 调用同一服务。"""
from django.core.management.base import BaseCommand, CommandError

from ingestion.models import ParseTask
from ingestion.services import (
    ParseClaimRejected, _ordinary_parse_queue,
    dispatch_document_events, process_parse_task, recover_stale_parses,
)


class Command(BaseCommand):
    help = '投递文档 outbox 并处理一批解析任务'

    def add_arguments(self, parser):
        parser.add_argument('--worker-id', default='ingestion-cli')
        parser.add_argument('--limit', type=int, default=100)
        parser.add_argument('--stale-seconds', type=int, default=3600)
        parser.add_argument('--broker', action='store_true', help='只投递Celery通知；解析由worker执行')
        parser.add_argument('--reconcile-queued-sources', action='store_true',
                            help='仅协调确定失效的普通初始排队来源；不投递或解析，不释放资源')
        parser.add_argument('--after-task-id', type=int, default=0,
                            help='来源协调的排队任务PK游标；使用输出last_scanned_id接续')

    def handle(self, *args, **options):
        if options['reconcile_queued_sources']:
            if options['broker']:
                raise CommandError('source coordination and broker delivery are separate actions')
            import json
            from ingestion.queued_sources import QueuedSourceUnavailable, reconcile_queued_sources
            try:
                result = reconcile_queued_sources(limit=options['limit'], after_task_id=options['after_task_id'])
            except (QueuedSourceUnavailable, ValueError) as error:
                raise CommandError(str(error)) from None
            self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return
        if options['after_task_id'] != 0:
            raise CommandError('after-task-id requires reconcile-queued-sources')
        worker_id = options['worker_id']
        limit = options['limit']
        stale_seconds = options['stale_seconds']
        if (not isinstance(worker_id, str) or not worker_id.strip() or not 0 < limit <= 1000
                or not 60 <= stale_seconds <= 86400):
            raise CommandError('worker-id and limit are invalid')
        if options['broker']:
            from ingestion.tasks import deliver_ingestion
            result = deliver_ingestion(worker_id=worker_id, limit=limit, stale_seconds=stale_seconds)
            self.stdout.write(self.style.SUCCESS(
                ' '.join(f'{name}={count}' for name, count in result.items())))
            return
        from operations.recovery_gate import recovery_locked
        if recovery_locked():
            raise CommandError('recovery_in_progress')
        recovered = recover_stale_parses(stale_seconds, limit)
        dispatched = dispatch_document_events(worker_id, limit)
        tasks = list(_ordinary_parse_queue().order_by('pk')[:limit])
        processed = 0
        skipped = 0
        for task in tasks:
            try:
                process_parse_task(task.pk)
            except (ParseClaimRejected, ParseTask.DoesNotExist):
                # The locked claim can reject work that changed after selection.
                skipped += 1
                continue
            processed += 1
        from documents.upload_group_sharing import consume_upload_group_shares
        shares = consume_upload_group_shares(limit=limit)
        self.stdout.write(self.style.SUCCESS(
            f'dispatched={dispatched} processed={processed} recovered={recovered} skipped={skipped} '
            f'group_shares_processed={shares["processed"]} group_shares_dependency_failed={shares["dependency_failed"]}'))
