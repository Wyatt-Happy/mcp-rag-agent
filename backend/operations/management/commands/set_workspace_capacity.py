"""CAS capacity adjustment without resetting actual consumption/reservations."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from documents.models import WorkspaceEvent
from identity.installation import InstallationError, _schema_ready
from knowledge_bases.installation_scope import installation_workspace
from operations.models import QuotaBucket
from operations.workspace_installation import _admit


class Command(BaseCommand):
    help = 'Plan or adjust one exact workspace capacity limit while preserving all accounting.'
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument('--target-database-sha256', required=True)
        for name in ('user-id', 'identity-revision', 'managed-revision', 'binding-revision',
                     'bucket-id', 'expected-limit', 'expected-reserved', 'expected-consumed', 'new-limit'):
            parser.add_argument('--' + name, type=int, required=True)
        parser.add_argument('--reason', required=True)
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        try:
            _schema_ready()
            parameters = {key: options[key] for key in ('target_database_sha256', 'user_id',
                'identity_revision', 'managed_revision', 'binding_revision')}
            if (not 1 <= options['new_limit'] < 2**63 or not options['reason'].strip()
                    or len(options['reason']) > 500):
                raise InstallationError('workspace_capacity_parameters_invalid')
            with transaction.atomic():
                actor = _admit(parameters)
                receipt = installation_workspace()
                buckets = list(QuotaBucket.objects.select_for_update().order_by('pk'))
                bucket = next((row for row in buckets if row.pk == options['bucket_id']), None)
                if (bucket is None or (bucket.limit, bucket.reserved, bucket.consumed) != (
                        options['expected_limit'], options['expected_reserved'], options['expected_consumed'])
                        or bucket.window_key != 'lifetime' or not bucket.enabled):
                    raise InstallationError('workspace_capacity_snapshot_changed')
                is_workspace = (
                    (bucket.scope_kind, bucket.scope_key, bucket.metric) in {
                        ('system', 'system', 'original_bytes'),
                        ('system', 'system:workspace_qa', 'model_tokens'),
                        ('system', 'system:workspace_qa', 'qa_concurrency')}
                    or bucket.scope_kind == 'knowledge_base' and bucket.scope_key == f'kb:{receipt.knowledge_base_id}'
                    or bucket.scope_kind == 'user' and bucket.scope_key.startswith('user:') and bucket.metric == 'original_bytes')
                if (not is_workspace or options['new_limit'] < bucket.reserved + bucket.consumed
                        or bucket.metric == 'qa_concurrency' and options['new_limit'] > 5):
                    raise InstallationError('workspace_capacity_limit_invalid')
                if bucket.scope_kind == 'user':
                    shared = [row for row in buckets if row.metric == 'original_bytes'
                        and row.scope_key in {'system', f'kb:{receipt.knowledge_base_id}'} and row.window_key == 'lifetime']
                    if len(shared) != 2 or options['new_limit'] > min(row.limit for row in shared):
                        raise InstallationError('workspace_capacity_limit_invalid')
                elif bucket.metric == 'original_bytes':
                    if QuotaBucket.objects.filter(scope_kind='user', metric='original_bytes',
                            window_key='lifetime', limit__gt=options['new_limit']).exists():
                        raise InstallationError('workspace_capacity_limit_invalid')
                before = {'limit': bucket.limit, 'reserved': bucket.reserved, 'consumed': bucket.consumed}
                self.stdout.write(json.dumps({'status': 'plan_only', 'bucket_id': bucket.pk, 'before': before,
                    'new_limit': options['new_limit'], 'window': bucket.window_key}, sort_keys=True))
                if options['apply'] and bucket.limit != options['new_limit']:
                    bucket.limit = options['new_limit']
                    bucket.save(update_fields=['limit', 'updated_at'])
                    WorkspaceEvent.objects.create(actor=actor, action='workspace_capacity_limit',
                        target_type='quota_bucket', target_id=bucket.pk, revision=1,
                        details={'before': before, 'new_limit': bucket.limit, 'reason': options['reason'].strip(),
                                 'initialization_id': str(receipt.initialization_id)})
                    _admit(parameters)
                    self.stdout.write(json.dumps({'status': 'limit_updated', 'bucket_id': bucket.pk,
                        'limit': bucket.limit, 'reserved': bucket.reserved, 'consumed': bucket.consumed}, sort_keys=True))
        except InstallationError as error:
            raise CommandError(str(error)) from None
        except (DatabaseError, PermissionError):
            raise CommandError('workspace_capacity_configuration_or_database_unavailable') from None
        except (TypeError, ValueError):
            raise CommandError('workspace_capacity_parameters_invalid') from None
