"""Repeatable private-model preliminary review consumer; no new daemon."""
import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from reviews.local_screening import consume_local_screening


class Command(BaseCommand):
    help = 'Screen latest completed parses within one reviewer and machine scope; model suggestions remain pending.'

    def add_arguments(self, parser):
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--knowledge-base', type=int, required=True)
        parser.add_argument('--service-account-id', type=int, required=True)
        parser.add_argument('--credential-revision', type=int, required=True)
        parser.add_argument('--limit', type=int, default=10)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        if actor is None:
            raise CommandError('Reviewer identity unavailable')
        try:
            result = consume_local_screening(actor, options['knowledge_base'],
                service_account_id=options['service_account_id'], credential_revision=options['credential_revision'],
                limit=options['limit'])
        except (PermissionError, ValueError) as error:
            raise CommandError('Local screening scope or configuration unavailable') from error
        self.stdout.write(json.dumps(result, sort_keys=True))
