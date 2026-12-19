"""Interactive local installation; secret material is never an argument."""
from getpass import GetPassWarning, getpass
import warnings

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils.dateparse import parse_datetime
from django.views.decorators.debug import sensitive_variables

from identity.installation import InstallationError, initialize_installation, preflight_installation


class Command(BaseCommand):
    help = 'Initialize one human administrator locally, on an uninitialized installation only.'
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument('--mode', choices=['new', 'existing'], required=True)
        parser.add_argument('--user-id', type=int)
        parser.add_argument('--expected-revision', type=int, required=True)
        parser.add_argument('--expires-at', required=True)
        parser.add_argument('--review-due-at', required=True)
        parser.add_argument('--reason', required=True)

    @sensitive_variables()
    def handle(self, *args, **options):
        try:
            parameters = {'mode': options['mode'], 'subject_id': options['user_id'],
                          'expected_revision': options['expected_revision'],
                          'expires_at': parse_datetime(options['expires_at']),
                          'review_due_at': parse_datetime(options['review_due_at']), 'reason': options['reason']}
            preflight_installation(**parameters)
            if options['mode'] == 'new':
                with warnings.catch_warnings():
                    warnings.simplefilter('error', GetPassWarning)
                    username = getpass('First human username (hidden): ')
                    password = getpass('New password (hidden): ')
                    confirmation = getpass('Repeat new password (hidden): ')
                parameters.update(username=username, password=password, confirm_password=confirmation)
            result = initialize_installation(**parameters)
        except InstallationError as error:
            if str(error) == 'already_initialized':
                self.stdout.write('already_initialized; no identity changes')
                return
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
        self.stdout.write('Identity initialized; business scope still requires configuration. '
                          'Use maintain_installation_identity after natural expiry; log in again after maintenance.')
