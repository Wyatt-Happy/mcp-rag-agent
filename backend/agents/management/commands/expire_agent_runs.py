from django.core.management.base import BaseCommand, CommandError

from agents.services import expire_runs


class Command(BaseCommand):
    help = 'Close overdue Agent runs and reconcile reserved model budgets without replay.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=100)

    def handle(self, *args, **options):
        try:
            expired = expire_runs(limit=options['limit'])
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f'Expired Agent runs: {expired}')
