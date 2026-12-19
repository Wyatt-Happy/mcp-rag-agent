"""Manage an offline recovery execution; status emits its bounded source plan."""
import json
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from operations.recovery_execution import (
    abandon_recovery_execution, begin_recovery_execution, recovery_execution_status,
)
from operations.recovery_readiness import recovery_execution_readiness
from operations.recovery_index_inventory import recovery_index_inventory
from operations.recovery_task_inventory import recovery_task_inventory
from operations.recovery_quota_inventory import recovery_quota_inventory
from operations.recovery_quota_owners import recovery_quota_owners
from operations.recovery_artifact_history import recovery_artifact_history
from operations.recovery_cleanup_history import recovery_cleanup_history


class Command(BaseCommand):
    help = 'Inspect/manage an offline recovery execution; never releases its fences.'

    def add_arguments(self, parser):
        parser.add_argument('mode', choices=['begin', 'status', 'readiness', 'index-inventory', 'graph-inventory', 'task-inventory', 'quota-inventory', 'quota-owners', 'artifact-history', 'cleanup-history', 'abandon'])
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--library-id', type=int, required=True)
        parser.add_argument('--execution-id')
        parser.add_argument('--manifest-file')
        parser.add_argument('--access-start', type=int)
        parser.add_argument('--access-target', type=int)
        parser.add_argument('--event-start', type=int)
        parser.add_argument('--event-target', type=int)
        parser.add_argument('--expected-policy-version', type=int)
        parser.add_argument('--reason', default='')
        parser.add_argument('--max-rows', type=int, default=1000)
        parser.add_argument('--budget-seconds', type=float, default=5)

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        if actor is None:
            raise CommandError('Recovery operator is unavailable')
        if options['mode'] == 'begin':
            if not options['manifest_file'] or options['execution_id']:
                raise CommandError('Begin requires a manifest file and generates a new execution ID')
            with Path(options['manifest_file']).open('r', encoding='utf-8') as source:
                text = source.read(1024 * 1024 + 1)
            if len(text) > 1024 * 1024:
                raise CommandError('Recovery manifest exceeds size limit')
            execution = begin_recovery_execution(actor, options['library_id'], json.loads(text),
                access_start=options['access_start'], access_target=options['access_target'],
                event_start=options['event_start'], event_target=options['event_target'],
                expected_policy_version=options['expected_policy_version'], reason=options['reason'])
            execution_id = execution.pk
        else:
            if not options['execution_id'] or any(options[key] is not None for key in (
                    'manifest_file', 'access_start', 'access_target', 'event_start', 'event_target')):
                raise CommandError('Existing execution required; its manifest and bounds cannot be replaced')
            execution_id = options['execution_id']
            if options['mode'] == 'abandon':
                execution = abandon_recovery_execution(actor, options['library_id'], execution_id,
                    expected_policy_version=options['expected_policy_version'], reason=options['reason'])
                self.stdout.write(json.dumps({'execution_id': str(execution.pk), 'state': execution.state,
                                             'traffic_permitted': False}))
                return
        inventories = {'index-inventory': recovery_index_inventory,
            'task-inventory': recovery_task_inventory,
            'quota-inventory': recovery_quota_inventory, 'quota-owners': recovery_quota_owners,
            'artifact-history': recovery_artifact_history, 'cleanup-history': recovery_cleanup_history}
        if options['mode'] == 'graph-inventory':
            if not settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
                raise CommandError('Knowledge graph not installed')
            from operations.recovery_graph_inventory import recovery_graph_inventory
            inventories['graph-inventory'] = recovery_graph_inventory
        if options['mode'] in inventories:
            inventory = inventories[options['mode']]
            self.stdout.write(json.dumps(inventory(actor, options['library_id'], execution_id,
                max_rows=options['max_rows'], budget_seconds=options['budget_seconds'])))
            return
        operation = recovery_execution_readiness if options['mode'] == 'readiness' else recovery_execution_status
        self.stdout.write(json.dumps(operation(actor, options['library_id'], execution_id)))
