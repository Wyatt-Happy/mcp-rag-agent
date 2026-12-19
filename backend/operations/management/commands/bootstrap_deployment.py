"""Deployment bootstrap service: finish setup automatically after the first web install."""
from django.core.management.base import BaseCommand

from operations.deployment_bootstrap import bootstrap_once, run_forever


class Command(BaseCommand):
    help = 'Wait for the first web install, then sign anchors, issue machine identities and bind the collector.'

    def add_arguments(self, parser):
        parser.add_argument('--signer-dir', required=True)
        parser.add_argument('--state-file', required=True)
        parser.add_argument('--host-id', required=True)
        parser.add_argument('--deployment-id', required=True)
        parser.add_argument('--once', action='store_true', help='Run one pass and print its result.')

    def handle(self, *args, **options):
        settings = {key: options[key] for key in ('signer_dir', 'state_file', 'host_id', 'deployment_id')}
        if options['once']:
            self.stdout.write(bootstrap_once(**settings))
            return
        run_forever(**settings)
