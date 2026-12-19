"""One OS-controlled bootstrap; never accepts secret material as an argument."""
from getpass import GetPassWarning, getpass
import warnings

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils.dateparse import parse_datetime
from django.views.decorators.debug import sensitive_variables

from identity.legacy_bootstrap import bootstrap_legacy_administrator, preflight_legacy_administrator


class Command(BaseCommand):
    help = 'Initialize the configured existing legacy administrator once, without creating or reviving users.'

    def add_arguments(self, parser):
        parser.add_argument('--user-id', type=int, required=True)
        parser.add_argument('--responsible-id', type=int, required=True)
        parser.add_argument('--expected-revision', type=int, required=True)
        parser.add_argument('--expires-at', required=True)
        parser.add_argument('--review-due-at', required=True)
        parser.add_argument('--reason', required=True)

    @sensitive_variables()
    def handle(self, *args, **options):
        try:
            parameters = {
                'responsible_id': options['responsible_id'],
                'expected_revision': options['expected_revision'],
                'expires_at': parse_datetime(options['expires_at']),
                'review_due_at': parse_datetime(options['review_due_at']),
                'reason': options['reason'],
            }
            preflight_legacy_administrator(options['user_id'], **parameters)
            # getpass otherwise warns and falls back to echoed stdin. Refuse that
            # fallback before reading any material when no hidden terminal exists.
            with warnings.catch_warnings():
                warnings.simplefilter('error', GetPassWarning)
                secret = getpass('Managed identity secret (hidden): ')
            result = bootstrap_legacy_administrator(options['user_id'], secret=secret, **parameters)
        except (PermissionError, ValueError, TypeError, DatabaseError, EOFError, KeyboardInterrupt, GetPassWarning):
            raise CommandError('Legacy administrator bootstrap failed') from None
        self.stdout.write(
            f'binding_id={result["binding_id"]} identity_revision={result["identity_revision"]} '
            f'managed_revision={result["managed_revision"]}')
