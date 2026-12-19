"""Renew the same naturally expired installation subject through real factors."""
from getpass import GetPassWarning, getpass
import warnings

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils.dateparse import parse_datetime
from django.views.decorators.debug import sensitive_variables

from identity.installation import (InstallationError, maintain_installation_identity,
                                   preflight_installation_maintenance)


class Command(BaseCommand):
    help = 'Maintain only the same self-responsible installation administrator after natural expiry.'
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument('--user-id', type=int, required=True)
        parser.add_argument('--identity-revision', type=int, required=True)
        parser.add_argument('--managed-revision', type=int, required=True)
        parser.add_argument('--binding-revision', type=int, required=True)
        parser.add_argument('--expires-at', required=True)
        parser.add_argument('--review-due-at', required=True)
        parser.add_argument('--reason', required=True)

    @sensitive_variables()
    def handle(self, *args, **options):
        try:
            parameters = {'identity_revision': options['identity_revision'],
                          'managed_revision': options['managed_revision'],
                          'binding_revision': options['binding_revision'],
                          'expires_at': parse_datetime(options['expires_at']),
                          'review_due_at': parse_datetime(options['review_due_at']), 'reason': options['reason']}
            factor_required = preflight_installation_maintenance(options['user_id'], **parameters)
            with warnings.catch_warnings():
                warnings.simplefilter('error', GetPassWarning)
                password = getpass('Original password (hidden): ')
                factor = getpass('Enabled MFA code or one-use recovery code (hidden): ') if factor_required else None
            result = maintain_installation_identity(options['user_id'], password=password, factor=factor, **parameters)
        except InstallationError as error:
            raise CommandError(str(error)) from None
        except PermissionError:
            raise CommandError('installation_configuration_unavailable') from None
        except DatabaseError:
            raise CommandError('installation_database_unavailable') from None
        except (ValueError, TypeError, EOFError, KeyboardInterrupt, GetPassWarning):
            raise CommandError('installation_input_unavailable_or_invalid') from None
        self.stdout.write(
            f'user_id={result["user_id"]} binding_id={result["binding_id"]} '
            f'binding_revision={result["binding_revision"]} identity_revision={result["identity_revision"]} '
            f'managed_revision={result["managed_revision"]} '
            f'review_due_at={result["review_due_at"]} expires_at={result["expires_at"]}')
        self.stdout.write('Lifecycle extended; all old sessions are invalid. Log in with the original credentials.')
