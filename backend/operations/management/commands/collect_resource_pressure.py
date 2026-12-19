"""Controlled one-shot entry for the same sampler used by the existing beat."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from operations.resource_pressure_sampling import collect_resource_pressure


class Command(BaseCommand):
    help = 'Collect real configured Linux resource measurements once; never resume a hold.'

    def handle(self, *args, **options):
        try:
            pressure = collect_resource_pressure()
        except (DatabaseError, OSError, ValueError, TypeError, RuntimeError) as error:
            raise CommandError('Resource collection refused') from error
        if not pressure.sample_ok:
            raise CommandError('Resource collection failed; a failed sample was recorded and holds retained')
        self.stdout.write(json.dumps({'host_id': pressure.host_id, 'generation': pressure.generation,
            'sequence': pressure.sequence, 'revision': pressure.revision,
            'sample_ok': pressure.sample_ok, 'hold_level': pressure.hold_level}))
