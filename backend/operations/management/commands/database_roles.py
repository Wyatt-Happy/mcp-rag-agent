"""Generate a reviewable SQL file or inspect the actual runtime connection."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from operations.database_roles import DatabaseRoleError, database_role_plan, inspect_database_role


class Command(BaseCommand):
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('action', choices=('plan', 'verify'))
        parser.add_argument('--runtime-role', required=True)
        parser.add_argument('--owner-role', required=True)
        parser.add_argument('--schema', default='public')
        parser.add_argument('--database-name', required=True)
        parser.add_argument('--database', default='default')
        parser.add_argument('--output')

    def handle(self, *args, **options):
        bindings = {key: options[key] for key in ('runtime_role', 'owner_role', 'schema', 'database_name')}
        try:
            if options['action'] == 'plan':
                if not options['output']:
                    raise CommandError('plan requires --output')
                result = database_role_plan(**bindings)
                with open(options['output'], 'x', encoding='utf-8', newline='\n') as target:
                    target.write(result.pop('sql'))
            else:
                if options['output']:
                    raise CommandError('verify does not accept --output')
                result = inspect_database_role(**bindings, using=options['database'])
            self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
            if options['action'] == 'verify' and not result['passed']:
                raise CommandError('Database runtime role verification failed')
        except (DatabaseRoleError, DatabaseError, OSError) as error:
            raise CommandError('Database role plan/verification unavailable') from error
