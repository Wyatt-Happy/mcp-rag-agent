"""Capture one deployment-configured local backup through the owned service."""
import json

from django.core.management.base import BaseCommand, CommandError

from operations.backups.local import capture_local_backup


class Command(BaseCommand):
    help = 'Capture one controlled local backup without enabling recovery traffic.'

    def add_arguments(self, parser):
        parser.add_argument('--backup-id', required=True)

    def handle(self, *args, **options):
        try:
            result = capture_local_backup(backup_id=options['backup_id'])
        except (OSError, ValueError, TypeError, RuntimeError):
            raise CommandError('Local backup capture refused') from None
        self.stdout.write(json.dumps(result, sort_keys=True, separators=(',', ':')))
