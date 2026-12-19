"""Place restored scopes under an additive, audited recovery hold."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from knowledge_bases.recovery import quarantine_recovered_library


class Command(BaseCommand):
    help = 'Quarantine restored libraries while MCP_RAG_RECOVERY_LOCK is enabled; does not reopen access.'

    def add_arguments(self, parser):
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--library-id', type=int, nargs='+', required=True)
        parser.add_argument('--authorization-unknown', action='store_true')
        parser.add_argument('--content-unknown', action='store_true')
        parser.add_argument('--reason', required=True)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        if actor is None:
            raise CommandError('Recovery operator is unavailable')
        libraries = []
        with transaction.atomic():
            for library_id in sorted(set(options['library_id'])):
                libraries.append(quarantine_recovered_library(actor, library_id,
                    authorization_unknown=options['authorization_unknown'],
                    content_unknown=options['content_unknown'], reason=options['reason']))
        for library in libraries:
            self.stdout.write(f'Quarantined library {library.pk}; policy {library.policy_version}')
