"""List bounded original-file checks or verify one version's actual bytes."""
import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from operations.recovery_objects import recovery_object_inventory, recovery_object_page, verify_recovered_object


class Command(BaseCommand):
    help = 'Offline recovery object byte checks; no publication or content approval.'

    def add_arguments(self, parser):
        parser.add_argument('mode', choices=['list', 'verify', 'inventory'])
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--library-id', type=int, required=True)
        parser.add_argument('--execution-id', required=True)
        parser.add_argument('--version-id', type=int)
        parser.add_argument('--after', type=int, default=0)
        parser.add_argument('--limit', type=int, default=25)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        if actor is None:
            raise CommandError('Recovery operator is unavailable')
        if options['mode'] == 'verify':
            if options['version_id'] is None or options['after'] or options['limit'] != 25:
                raise CommandError('Verify requires one version; pagination is for list')
            check = verify_recovered_object(actor, options['library_id'], options['execution_id'], options['version_id'])
            result = {'check_id': check.pk, 'version_id': check.version_id, 'outcome': check.outcome,
                      'code': check.code, 'traffic_permitted': False}
        elif options['mode'] == 'list':
            if options['version_id'] is not None:
                raise CommandError('List uses bounded pagination, not a version argument')
            result = recovery_object_page(actor, options['library_id'], options['execution_id'],
                                          after=options['after'], limit=options['limit'])
        else:
            if options['version_id'] is not None or options['after'] or options['limit'] != 25:
                raise CommandError('Inventory summarizes one complete execution scope')
            result = recovery_object_inventory(actor, options['library_id'], options['execution_id'])
        self.stdout.write(json.dumps(result))
