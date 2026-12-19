"""One bounded, mutually exclusive refresh for a deployment-owned timer."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from operations.anchor_sealing import (
    AnchorSealingError, read_anchor_sealing_configuration, refresh_installation_anchors,
)
from operations.authorization_anchor import AnchorVerificationError


class Command(BaseCommand):
    help = 'Verify the previous trusted prefix and publish one fresh installation anchor generation.'
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument('--configuration-file', required=True)
        parser.add_argument('--max-events', type=int, default=10000)
        parser.add_argument('--budget-seconds', type=int, default=10)

    def handle(self, *args, **options):
        try:
            config = read_anchor_sealing_configuration(options['configuration_file'])
            result = refresh_installation_anchors(config, max_events=options['max_events'],
                                                  budget_seconds=options['budget_seconds'])
        except (AnchorSealingError, AnchorVerificationError) as error:
            raise CommandError(str(error)) from None
        except (OSError, DatabaseError, TypeError, ValueError):
            raise CommandError('anchor_sealing_refresh_unavailable') from None
        self.stdout.write(json.dumps(result, sort_keys=True))
