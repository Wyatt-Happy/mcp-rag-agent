"""Provision exact bounded machine identities after the human installation."""
import json
import hashlib

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.utils.dateparse import parse_datetime

from identity.installation import InstallationError, _schema_ready
from identity.models import ManagedLocalIdentity, ServiceAccount
from identity.services import issue_service_account
from knowledge_bases.installation_scope import installation_workspace
from operations.workspace_installation import _admit


class Command(BaseCommand):
    help = 'Plan/apply exact workspace workers, or one deployment-bound resource collector identity.'
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument('--target-database-sha256', required=True)
        parser.add_argument('--user-id', type=int, required=True)
        parser.add_argument('--identity-revision', type=int, required=True)
        parser.add_argument('--managed-revision', type=int, required=True)
        parser.add_argument('--binding-revision', type=int, required=True)
        parser.add_argument('--initialization-id', required=True)
        parser.add_argument('--expires-at', required=True)
        parser.add_argument('--resource-pressure-host-id')
        parser.add_argument('--resource-pressure-generation')
        parser.add_argument('--graph-extraction', action='store_true',
                            help='Issue only the nightly knowledge-graph extraction machine.')
        parser.add_argument('--deletion-worker', action='store_true',
                            help='Issue only the authenticated physical deletion machine.')
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        try:
            _schema_ready()
            parameters = {key: options[key] for key in ('target_database_sha256', 'user_id',
                'identity_revision', 'managed_revision', 'binding_revision')}
            expires_at = parse_datetime(options['expires_at'])
            with transaction.atomic():
                actor = _admit(parameters)
                receipt = installation_workspace()
                if str(receipt.initialization_id) != options['initialization_id']:
                    raise InstallationError('workspace_initialization_changed')
                from operations.authorization_gate import require_authorization_anchor
                require_authorization_anchor('knowledge_base', receipt.knowledge_base_id)
                from identity.services import _validate_expiry
                _validate_expiry(expires_at)
                if expires_at > ManagedLocalIdentity.objects.get(user=actor).expires_at:
                    raise InstallationError('workspace_service_outlives_administrator')
                prefix = f'workspace-{receipt.initialization_id.hex[:12]}'
                definitions = [
                    (prefix + '-classification', ['documents.intake_classify']),
                    (prefix + '-parse', ['ingestion.parse']),
                ]
                if options.get('graph_extraction'):
                    if not settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
                        raise InstallationError('knowledge_graph_not_installed')
                    definitions = [(prefix + '-graph', ['knowledge_graph.extract'])]
                if options.get('deletion_worker'):
                    definitions = [(prefix + '-deletion', ['documents.delete_core'])]
                host_id = options.get('resource_pressure_host_id')
                generation = options.get('resource_pressure_generation')
                if host_id is not None or generation is not None:
                    from operations.resource_pressure import _label
                    config = settings.MCP_RAG_RESOURCE_PRESSURE_CONFIG
                    hosts = config.get('hosts') if isinstance(config, dict) else None
                    descriptor = hosts.get(host_id) if isinstance(hosts, dict) and isinstance(host_id, str) else None
                    if (not _label(host_id) or not _label(generation)
                            or not isinstance(descriptor, dict) or descriptor.get('generation') != generation
                            or len('operations.resource_pressure:' + host_id) > 128):
                        raise InstallationError('workspace_collector_host_changed')
                    suffix = hashlib.sha256(host_id.encode()).hexdigest()[:12]
                    definitions = [(prefix + '-pressure-' + suffix,
                                    ['operations.resource_pressure:' + host_id])]
                if ServiceAccount.objects.filter(name__in=[name for name, _ in definitions]).exists():
                    raise InstallationError('workspace_service_already_present')
                self.stdout.write(json.dumps({'status': 'plan_only', 'initialization_id': str(receipt.initialization_id),
                    'services': [{'name': name, 'scopes': scopes} for name, scopes in definitions],
                    'expires_at': expires_at.isoformat()}, sort_keys=True))
                if options['apply']:
                    rows = []
                    for name, scopes in definitions:
                        account = issue_service_account(actor, name=name, scopes=scopes, expires_at=expires_at,
                            reason='Deployment provisioned an exact native-workspace machine')
                        rows.append({'id': account.pk, 'credential_revision': account.credential_revision,
                            'revision': account.revision, 'scopes': scopes, 'expires_at': account.expires_at.isoformat()})
                    _admit(parameters)
                    self.stdout.write(json.dumps({'status': 'issued', 'services': rows}, sort_keys=True))
        except InstallationError as error:
            raise CommandError(str(error)) from None
        except (DatabaseError, PermissionError):
            raise CommandError('workspace_service_configuration_or_database_unavailable') from None
        except (ValueError, TypeError):
            raise CommandError('workspace_service_parameters_invalid') from None
