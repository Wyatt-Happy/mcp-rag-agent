"""Read-only approval files and managed, atomic scope creation commands."""
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from knowledge_bases.provisioning import (
    _human, request_scope_candidate, export_scope_candidate,
    cancel_scope_candidate, provision_scope_candidate,
)
from operations.authorization_anchor import _unique_pairs, _utc


def _read_json(path):
    with Path(path).open('rb') as source:
        raw = source.read(65537)
    if len(raw) > 65536:
        raise ValueError('Candidate input exceeds limit')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs)


class Command(BaseCommand):
    help = 'Request/export/cancel an inert candidate, or consume independently signed creation approval.'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['request', 'export', 'cancel', 'provision'])
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--candidate-id')
        parser.add_argument('--scope', choices=['organization', 'project', 'knowledge_base'])
        parser.add_argument('--parent-id', type=int)
        parser.add_argument('--owner-id', type=int)
        parser.add_argument('--expires-at')
        parser.add_argument('--metadata-file')
        parser.add_argument('--approval-file')
        parser.add_argument('--output')

    def handle(self, *args, **options):
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True).first()
        try:
            with transaction.atomic():
                _human(actor)
            if options['action'] == 'request':
                candidate = request_scope_candidate(actor, scope=options['scope'],
                    parent_id=options['parent_id'], owner_id=options['owner_id'],
                    metadata=_read_json(options['metadata_file']), expires_at=_utc(options['expires_at']))
                result = {'candidate_id': str(candidate.pk), 'resource_id': candidate.resource_id,
                          'status': candidate.status, 'candidate_sha256': candidate.snapshot_sha256}
            elif options['action'] == 'export':
                # No writes to candidate, approval, or baseline. Export targets
                # are exclusive: a prior operator artifact is never overwritten.
                result = export_scope_candidate(actor, options['candidate_id'])
                if options['output']:
                    with Path(options['output']).open('x', encoding='utf-8') as target:
                        json.dump(result, target, ensure_ascii=False, sort_keys=True)
                    result = {'candidate_sha256': result['candidate_sha256'], 'exported': True}
            elif options['action'] == 'cancel':
                candidate = cancel_scope_candidate(actor, options['candidate_id'])
                result = {'candidate_id': str(candidate.pk), 'status': candidate.status}
            else:
                # Authorize candidate access before reading the requested file.
                # A consumed retry does not require another approval file.
                from knowledge_bases.provisioning import _locked_candidate, _authority, _deployment
                with transaction.atomic():
                    candidate = _locked_candidate(options['candidate_id'])
                    _authority(actor, candidate.scope, candidate.parent_id, candidate.metadata, _deployment())
                    consumed = candidate.status == 'consumed'
                raw = b''
                if not consumed:
                    with Path(options['approval_file']).open('rb') as source:
                        raw = source.read(65537)
                resource = provision_scope_candidate(actor, options['candidate_id'], raw)
                result = {'resource_id': resource.pk, 'scope': candidate.scope, 'status': 'consumed'}
        except (OSError, ValueError, TypeError, RuntimeError, PermissionDenied, ObjectDoesNotExist, DatabaseError) as error:
            raise CommandError('Scope candidate operation refused') from error
        self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
