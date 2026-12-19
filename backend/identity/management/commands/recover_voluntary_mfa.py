"""Host-controlled recovery; there is deliberately no HTTP equivalent."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from identity.voluntary_mfa import MFAError, recover_mfa


class Command(BaseCommand):
    help = 'Revoke one active subject\'s opt-in factor using the controlled identity operator permission.'

    def add_arguments(self, parser):
        parser.add_argument('--actor', type=int, required=True)
        parser.add_argument('--subject', type=int, required=True)
        parser.add_argument('--expected-revision', type=int, required=True)
        parser.add_argument('--reason', required=True)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor']).first()
        try:
            revision = recover_mfa(actor, options['subject'],
                                   expected_revision=options['expected_revision'], reason=options['reason'])
        except (MFAError, DatabaseError) as error:
            raise CommandError('Controlled factor recovery failed') from error
        self.stdout.write(f'subject={options["subject"]} identity_revision={revision} factor_disabled=true')
