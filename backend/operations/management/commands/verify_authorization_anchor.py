"""Offline checkpoint inspection using explicitly pinned operator trust files."""
import json
import logging
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from knowledge_bases.recovery import recovery_operator
from operations.authorization_anchor import verify_authorization_anchor
from operations.recovery_execution import _offline


class Command(BaseCommand):
    help = 'Inspect an independently signed audit checkpoint offline; does not release any fence.'

    def add_arguments(self, parser):
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--anchor-file', required=True)
        parser.add_argument('--public-key-file', required=True)
        for name in ('deployment-id', 'dataset-id', 'chain-generation', 'key-id'):
            parser.add_argument('--' + name, required=True)
        parser.add_argument('--scope', choices=['organization', 'project', 'knowledge_base'], required=True)
        parser.add_argument('--scope-id', type=int, required=True)
        parser.add_argument('--minimum-sequence', type=int, required=True)
        parser.add_argument('--max-age-seconds', type=int, default=900)
        parser.add_argument('--max-events', type=int, default=10000)
        parser.add_argument('--budget-seconds', type=int, default=10)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        if actor is None:
            raise CommandError('Operator unavailable')
        try:
            with transaction.atomic():
                _offline()
                recovery_operator(actor)
            # Read limits apply before JSON/PEM parsing; neither input is a URL.
            with Path(options['anchor_file']).open('rb') as handle:
                raw = handle.read(65537)
            with Path(options['public_key_file']).open('rb') as handle:
                public_key = handle.read(8193)
            result = verify_authorization_anchor(actor, raw, public_key,
                expected={key: options[key] for key in (
                    'deployment_id', 'dataset_id', 'scope', 'scope_id', 'chain_generation', 'key_id')},
                minimum_sequence=options['minimum_sequence'], max_age_seconds=options['max_age_seconds'],
                max_events=options['max_events'], budget_seconds=options['budget_seconds'])
        except (OSError, ValueError, PermissionDenied) as error:
            logging.getLogger(__name__).error('authorization_anchor_rejected actor_id=%s', actor.pk)
            raise CommandError('Audit anchor verification failed') from error
        self.stdout.write(json.dumps(result, sort_keys=True))
