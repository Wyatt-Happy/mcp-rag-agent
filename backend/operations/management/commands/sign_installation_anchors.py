"""Run only as the isolated deployment signer, never as web/worker identity."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from operations.anchor_sealing import (
    AnchorSealingError, _read, read_anchor_sealing_configuration, sign_installation_anchor_candidate,
)
from operations.authorization_anchor import AnchorVerificationError


class Command(BaseCommand):
    help = 'Independently sign the exact approved first-install proposal and publish read-only trust.'
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument('--configuration-file', required=True)
        parser.add_argument('--candidate-file', required=True)
        parser.add_argument('--candidate-sha256', required=True)

    def handle(self, *args, **options):
        try:
            config = read_anchor_sealing_configuration(options['configuration_file'])
            raw = _read(options['candidate_file'], 262144, private=True)
            result = sign_installation_anchor_candidate(config, raw, expected_sha256=options['candidate_sha256'])
        except (AnchorSealingError, AnchorVerificationError) as error:
            raise CommandError(str(error)) from None
        except (OSError, DatabaseError, TypeError, ValueError):
            raise CommandError('anchor_sealing_signer_unavailable') from None
        self.stdout.write(json.dumps(result, sort_keys=True))
