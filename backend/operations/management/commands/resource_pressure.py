"""Operator import of measured telemetry and explicit scoped pressure recovery."""
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from operations.authorization_anchor import _unique_pairs
from operations.resource_pressure import _operator, record_resource_pressure, resume_resource_pressure


class Command(BaseCommand):
    help = 'Record bounded deployment-bound measurements or explicitly resume a cooled resource.'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['report', 'resume'])
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--file')
        parser.add_argument('--host-id')
        parser.add_argument('--expected-revision', type=int)
        parser.add_argument('--reason')

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        try:
            with transaction.atomic():
                _operator(actor)
            if options['action'] == 'report':
                if not options['file']:
                    raise ValueError
                with Path(options['file']).open('rb') as source:
                    raw = source.read(65537)
                if len(raw) > 65536:
                    raise ValueError
                sample = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs)
                pressure = record_resource_pressure(actor, sample)
            else:
                pressure = resume_resource_pressure(actor, options['host_id'],
                    options['expected_revision'], options['reason'])
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            raise CommandError('Resource pressure operation refused') from error
        self.stdout.write(json.dumps({'host_id': pressure.host_id, 'revision': pressure.revision,
            'hold_level': pressure.hold_level, 'sequence': pressure.sequence,
            'low_since': pressure.low_since.isoformat() if pressure.low_since else None}))
