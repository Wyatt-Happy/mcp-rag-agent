"""Controlled bootstrap; organizational administration never implies source-content access."""
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.management.base import BaseCommand, CommandError
from knowledge_bases.organization_governance import provision_organization


class Command(BaseCommand):
    help = 'Create an organization with an independently appointed security administrator'

    def add_arguments(self, parser):
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--administrator-id', type=int, required=True)
        parser.add_argument('--name', required=True)
        parser.add_argument('--clearance', type=int, choices=range(4), required=True)
        parser.add_argument('--reason', required=True)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id']).first()
        if actor is None:
            raise CommandError('Invalid provisioning identity')
        try:
            organization = provision_organization(actor, name=options['name'],
                administrator_id=options['administrator_id'], clearance=options['clearance'], reason=options['reason'])
        except (PermissionDenied, ValueError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f'Organization #{organization.pk} provisioned; policy version {organization.policy_version}')
