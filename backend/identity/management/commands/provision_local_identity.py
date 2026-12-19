"""秘密使用隐藏交互输入，不放命令参数、审计或stdout。"""
from getpass import getpass

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from identity.mfa import provision_local_identity


class Command(BaseCommand):
    help = 'Provision a managed local pilot account using a hidden TOTP-secret prompt.'

    def add_arguments(self, parser):
        parser.add_argument('--actor', type=int, required=True)
        parser.add_argument('--subject', type=int, required=True)
        parser.add_argument('--responsible', type=int, required=True)
        parser.add_argument('--expected-revision', type=int, required=True)
        parser.add_argument('--expires-at', required=True)
        parser.add_argument('--review-due-at', required=True)
        parser.add_argument('--reason', required=True)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor'], is_active=True).first()
        if actor is None or not actor.has_perm('identity.manage_managedlocalidentity'):
            raise CommandError('Managed identity provisioning is not permitted')
        try:
            identity = provision_local_identity(
                actor, options['subject'], responsible_id=options['responsible'],
                secret=getpass('TOTP secret (hidden): '),
                expires_at=parse_datetime(options['expires_at']),
                review_due_at=parse_datetime(options['review_due_at']),
                expected_revision=options['expected_revision'], reason=options['reason'])
        except (PermissionError, ValueError, EOFError) as error:
            raise CommandError('Managed identity provisioning failed') from error
        self.stdout.write(f'subject={identity.user_id} mfa_revision={identity.revision}')
