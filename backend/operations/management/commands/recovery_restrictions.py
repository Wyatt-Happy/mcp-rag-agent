"""Export authoritative restrictions or replay them under the offline fence."""
from pathlib import Path
import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from operations.recovery_replay import export_recovery_restrictions, replay_recovery_restrictions


class Command(BaseCommand):
    help = 'Signed library revoke/withdrawal replay only; never releases recovery quarantine.'

    def add_arguments(self, parser):
        parser.add_argument('mode', choices=['export', 'replay'])
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--library-id', type=int, required=True)
        parser.add_argument('--file', required=True)
        parser.add_argument('--plan-file')
        parser.add_argument('--access-after', type=int)
        parser.add_argument('--event-after', type=int)
        parser.add_argument('--expected-policy-version', type=int)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        if actor is None:
            raise CommandError('Recovery operator is unavailable')
        path = Path(options['file'])
        if options['mode'] == 'export':
            if options['expected_policy_version'] is not None or not options['plan_file']:
                raise CommandError('Export requires an execution plan file; expected policy is only for replay')
            with Path(options['plan_file']).open('r', encoding='utf-8') as source:
                plan_text = source.read(16385)
            if len(plan_text) > 16384:
                raise CommandError('Recovery plan exceeds size limit')
            plan = json.loads(plan_text)
            if isinstance(plan, dict) and 'plan' in plan:
                plan = plan['plan']
            exported = export_recovery_restrictions(actor, options['library_id'],
                plan=plan, access_after=options['access_after'], event_after=options['event_after'])
            # Never overwrite an existing independently retained journal.
            with path.open('x', encoding='utf-8') as destination:
                destination.write(exported['package'])
            self.stdout.write(f'Signed restrictions exported; next access-after {exported["access_through"]}; '
                              f'next event-after {exported["event_through"]}; not a complete recovery authorization.')
        else:
            if (options['access_after'] is not None or options['event_after'] is not None
                    or options['plan_file'] is not None or options['expected_policy_version'] is None):
                raise CommandError('Replay requires expected policy; cursors come from the signed package')
            with path.open('r', encoding='utf-8') as source:
                package = source.read(1024 * 1024 + 1)
            receipt = replay_recovery_restrictions(actor, options['library_id'], package,
                expected_policy_version=options['expected_policy_version'])
            self.stdout.write(f'Replayed restrictions; receipt {receipt.pk}; quarantine remains active.')
