"""Administrator moderation of a logical original; source relationships survive."""
import hashlib
import json

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from identity.administration import current_administrator
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import Conflict
from .models import Document, WorkspaceEvent
from .workspace import _operator


@transaction.atomic
def moderate_document(actor, document_id, *, action, reason, expected_revision, idempotency_key):
    # The actor lock also serializes this administrator's durable key namespace
    # across different documents. Role checks never depend on a target's existence.
    subject = _operator(actor)
    if current_administrator(actor) is None:
        raise PermissionError('Current administrator required')
    if (type(document_id) is not int or not 0 < document_id < 2**63
            or action not in ('block', 'unblock', 'delete')
            or type(expected_revision) is not int or not 0 < expected_revision < 2**63
            or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500
            or not isinstance(idempotency_key, str) or not 0 < len(idempotency_key.strip()) <= 128):
        raise ValueError('Invalid document moderation fields')
    reason, idempotency_key = reason.strip(), idempotency_key.strip()
    key_digest = hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest()
    parameters = {'document_id': document_id, 'action': action,
                  'reason': reason, 'expected_revision': expected_revision}
    # Keep historical block/unblock digests byte-compatible.
    if action == 'delete':
        parameters['idempotency_key'] = idempotency_key
    request_digest = hashlib.sha256(json.dumps(parameters, sort_keys=True,
        ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()

    previous = WorkspaceEvent.objects.filter(actor=subject, action='document_moderation',
        details__idempotency_key_digest=key_digest).first()
    if previous is not None:
        if previous.details.get('request_digest') != request_digest:
            raise Conflict('Idempotency key has different document moderation parameters')
        return {**previous.details['response'], 'replayed': True}

    candidate = Document.objects.filter(pk=document_id).values('knowledge_base_id').first()
    if candidate is None:
        raise Document.DoesNotExist
    library = KnowledgeBase.objects.select_for_update().get(pk=candidate['knowledge_base_id'])
    document = Document.objects.select_for_update().get(pk=document_id)
    if document.knowledge_base_id != library.pk:
        raise Conflict('Document scope changed')
    # Recheck the same current identity and recovery fences after target locks.
    _operator(actor)
    if current_administrator(actor) is None:
        raise PermissionError('Current administrator required')

    if document.workspace_deleted_at is not None:
        raise Conflict('Document was already application deleted')
    if document.workspace_revision != expected_revision:
        raise Conflict('Document revision changed')
    blocked = action in ('block', 'delete')
    if action == 'delete':
        document.workspace_deleted_at = timezone.now()
        document.globally_blocked = True
        document.workspace_revision += 1
        document.save(update_fields=['workspace_deleted_at', 'globally_blocked', 'workspace_revision'])
    elif document.globally_blocked != blocked:
        document.globally_blocked = blocked
        document.workspace_revision += 1
        document.save(update_fields=['globally_blocked', 'workspace_revision'])
    if blocked and settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
        from knowledge_graph.deletion import stop_document_extractions
        stop_document_extractions(document)
    response = {'document_id': document.pk, 'action': action,
        'globally_blocked': document.globally_blocked, 'revision': document.workspace_revision}
    if action == 'delete':
        response['deleted_at'] = document.workspace_deleted_at.isoformat()
    WorkspaceEvent.objects.create(actor=subject, action='document_moderation',
        target_type='document', target_id=document.pk, revision=document.workspace_revision,
        details={'idempotency_key_digest': key_digest, 'request_digest': request_digest,
                 'reason': reason, 'response': response})
    return {**response, 'replayed': False}
