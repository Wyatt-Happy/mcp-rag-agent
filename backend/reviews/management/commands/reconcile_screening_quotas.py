"""Recover terminal local-screening accounting without a model request."""
import json

from django.core.management.base import BaseCommand, CommandError

from reviews.local_screening import reconcile_screening_quotas


class Command(BaseCommand):
    help = 'Settle pending quota for completed, deferred or retired local screening tasks.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=100)
        parser.add_argument('--after-task-id', type=int, default=0)

    def handle(self, *args, **options):
        try:
            result = reconcile_screening_quotas(limit=options['limit'], after_task_id=options['after_task_id'])
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(json.dumps(result, sort_keys=True))
