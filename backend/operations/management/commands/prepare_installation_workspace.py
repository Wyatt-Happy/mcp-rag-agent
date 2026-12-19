"""The default is a read-only plan; --apply requires its exact target and CAS."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from identity.installation import InstallationError
from operations.workspace_installation import (continue_workspace_installation,
    installation_database_fingerprint, preflight_workspace_installation)


class Command(BaseCommand):
    help = 'Prepare the first business scope on an explicitly targeted, initialized but completely scopeless instance.'
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument('--database-fingerprint', action='store_true')
        parser.add_argument('--target-database-sha256')
        parser.add_argument('--user-id', type=int)
        parser.add_argument('--identity-revision', type=int)
        parser.add_argument('--managed-revision', type=int)
        parser.add_argument('--binding-revision', type=int)
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        if options['database_fingerprint']:
            if options['apply']:
                raise CommandError('workspace_plan_before_apply_required')
            self.stdout.write(installation_database_fingerprint())
            return
        parameters = {key: options[key] for key in ('target_database_sha256', 'user_id',
            'identity_revision', 'managed_revision', 'binding_revision')}
        try:
            plan = preflight_workspace_installation(**parameters)
            self.stdout.write(json.dumps(plan, ensure_ascii=False, sort_keys=True))
            if options['apply']:
                self.stdout.write(json.dumps(continue_workspace_installation(**parameters),
                                             ensure_ascii=False, sort_keys=True))
        except InstallationError as error:
            raise CommandError(str(error)) from None
        except (DatabaseError, PermissionError):
            raise CommandError('workspace_configuration_or_database_unavailable') from None
        except (ValueError, TypeError):
            raise CommandError('workspace_configuration_or_parameters_invalid') from None
