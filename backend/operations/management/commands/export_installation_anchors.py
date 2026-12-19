"""Export the exact first-install scope proposal; does not read a private key."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from operations.anchor_sealing import (
    AnchorSealingError, _sha, export_installation_anchor_candidate,
    read_anchor_sealing_configuration, write_installation_anchor_candidate,
)
from operations.authorization_anchor import AnchorVerificationError


class Command(BaseCommand):
    help = 'Export a bounded first-install authorization proposal using independent deployment pins.'
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument('--configuration-file', required=True)
        parser.add_argument('--output-file', required=True)
        parser.add_argument('--max-events', type=int, default=10000)
        parser.add_argument('--budget-seconds', type=int, default=10)

    def handle(self, *args, **options):
        try:
            config = read_anchor_sealing_configuration(options['configuration_file'])
            raw = export_installation_anchor_candidate(config, max_events=options['max_events'],
                                                       budget_seconds=options['budget_seconds'])
            write_installation_anchor_candidate(options['output_file'], raw)
        except (AnchorSealingError, AnchorVerificationError) as error:
            raise CommandError(str(error)) from None
        except (OSError, DatabaseError, TypeError, ValueError):
            raise CommandError('anchor_sealing_export_unavailable') from None
        self.stdout.write(json.dumps({'status': 'proposal_exported', 'candidate_sha256': _sha(raw),
            'bytes': len(raw), 'trust_created': False, 'traffic_permitted': False}, sort_keys=True))
