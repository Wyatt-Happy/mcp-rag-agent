from django.core.management.base import BaseCommand, CommandError

from conversation.services import reconcile_model_quotas
from conversation.model_invalidation import reconcile_model_changed_runs
from conversation.clarification import expire_pending_clarifications


class Command(BaseCommand):
    help = 'Reconcile terminal conversation reservations without resuming cancelled work.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=100)

    def handle(self, *args, **options):
        try:
            if not 1 <= options['limit'] <= 1000:
                raise ValueError('Reconciliation batch must be between 1 and 1000')
            transitions = reconcile_model_changed_runs(limit=min(options['limit'], 200))
            expired = expire_pending_clarifications(limit=options['limit'])
            count = reconcile_model_quotas(limit=options['limit'])
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f'Reconciled conversation runs: {count}')
        self.stdout.write(f'Advanced model invalidations: {transitions}')
        self.stdout.write(f'Expired clarification waits: {expired}')
