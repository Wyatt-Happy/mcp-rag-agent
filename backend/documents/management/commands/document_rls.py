"""Offline installation source or read-only validation; never apply SQL."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from documents.rls_policy import document_rls_plan
from operations.database_roles import DatabaseRoleError, inspect_database_role


class Command(BaseCommand):
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('action', choices=('plan', 'verify'))
        for name in ('runtime-role', 'predicate-role', 'owner-role', 'database-name'):
            parser.add_argument('--' + name, required=True)
        parser.add_argument('--schema', default='public')
        parser.add_argument('--database', default='default')
        parser.add_argument('--output')

    def handle(self, *args, **options):
        bindings = {name: options[name] for name in (
            'runtime_role', 'owner_role', 'database_name', 'schema')}
        try:
            if options['action'] == 'plan':
                if not options['output']:
                    raise CommandError('plan requires an exclusive --output file')
                result = document_rls_plan(**bindings, predicate_role=options['predicate_role'],
                                           using=options['database'])
                with open(options['output'], 'x', encoding='utf-8', newline='\n') as target:
                    target.write(result.pop('sql'))
                result.pop('body')
                result.pop('definition')
            else:
                if options['output']:
                    raise CommandError('verify does not write a file')
                result = inspect_database_role(**bindings, using=options['database'],
                    document_predicate_role=options['predicate_role'])
            self.stdout.write(json.dumps(result, sort_keys=True))
            if options['action'] == 'verify' and not result['passed']:
                raise CommandError('Document read pilot installation verification failed')
        except (DatabaseRoleError, DatabaseError, OSError) as error:
            raise CommandError('Document read pilot plan/verification unavailable') from error
