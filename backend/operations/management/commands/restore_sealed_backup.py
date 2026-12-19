"""Export an explicitly selected sealed generation to a new offline directory."""
import json

from django.core.management.base import BaseCommand, CommandError

from operations.backups.restore import restore_sealed_generation
from operations.backups.transport import BackupUnavailable


class Command(BaseCommand):
    help = 'Verify/decrypt backup materials offline; never restore a live database or permit traffic.'

    def add_arguments(self, parser):
        parser.add_argument('--backup-id', required=True)
        parser.add_argument('--sealed-root', required=True)
        parser.add_argument('--manifest-sha256', required=True)
        parser.add_argument('--output', required=True)

    def handle(self, *args, **options):
        try:
            receipt = restore_sealed_generation(backup_id=options['backup_id'],
                sealed_root=options['sealed_root'], manifest_sha256=options['manifest_sha256'],
                output=options['output'])
        except (BackupUnavailable, OSError, ValueError, RuntimeError, KeyError, TypeError):
            raise CommandError('Sealed backup material restoration refused; business remains isolated') from None
        self.stdout.write(json.dumps(receipt, sort_keys=True, separators=(',', ':')))
