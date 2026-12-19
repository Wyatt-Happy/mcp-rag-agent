"""Move expired preliminary-model claims to manual review without inference."""
import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from reviews.local_screening import expire_local_screening


class Command(BaseCommand):
    help = 'Close expired local screening claims within the current reviewer scope.'

    def add_arguments(self, parser):
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--knowledge-base', type=int, required=True)
        parser.add_argument('--limit', type=int, default=100)
        parser.add_argument('--after-task-id', type=int, default=0)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        if actor is None:
            raise CommandError('Reviewer identity unavailable')
        try:
            result = expire_local_screening(actor, options['knowledge_base'],
                limit=options['limit'], after_task_id=options['after_task_id'])
        except (PermissionError, ValueError) as error:
            raise CommandError('Screening expiry scope or parameters unavailable') from error
        self.stdout.write(json.dumps(result, sort_keys=True))
