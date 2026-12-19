"""One controlled initialization of the explicitly configured existing human."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from identity.administration import initialize_administrator


class Command(BaseCommand):
    help = 'Bind the configured existing human administrator once; never creates an account.'

    def add_arguments(self, parser):
        parser.add_argument('--user-id', type=int, required=True)
        parser.add_argument('--expected-revision', type=int, required=True)
        parser.add_argument('--reason', required=True)

    def handle(self, *args, **options):
        user = get_user_model().objects.filter(pk=options['user_id']).first()
        try:
            binding = initialize_administrator(
                user, expected_revision=options['expected_revision'], reason=options['reason'])
        except (PermissionError, ValueError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f'Administrator binding #{binding.pk} initialized')
