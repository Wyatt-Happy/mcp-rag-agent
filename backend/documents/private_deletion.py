"""Uploader-only logical deletion; sharing history permanently closes this path."""
import hashlib
import json

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import Conflict
from .governance import RetentionBlocked, ensure_version_deletable
from .models import Document, DocumentVersion, FileAssignment, GroupFile, WorkspaceEvent
from .standard_retention import current_standard_proof_retention
from .workspace import _known_uploads, _operator


@transaction.atomic
def delete_private_original(actor, document_id, *, expected_revision, idempotency_key):
    subject = _operator(actor)
    if (any(type(value) is not int or not 0 < value < 2**63
            for value in (document_id, expected_revision))
            or not isinstance(idempotency_key, str) or not 0 < len(idempotency_key.strip()) <= 128
            or '\x00' in idempotency_key):
        raise ValueError('Invalid private deletion fields')
    key_digest = hashlib.sha256(idempotency_key.strip().encode('utf-8')).hexdigest()
    request_digest = hashlib.sha256(json.dumps(
        {'document_id': document_id, 'expected_revision': expected_revision},
        sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    # The actor lock gives private deletion its own durable key namespace.
    previous = WorkspaceEvent.objects.filter(actor=subject, action='private_document_deletion',
        details__idempotency_key_digest=key_digest).first()
    if previous is not None:
        if previous.details.get('request_digest') != request_digest:
            raise Conflict('Private deletion key parameters changed')
        return {**previous.details['response'], 'replayed': True}

    candidate = Document.objects.filter(pk=document_id).values('knowledge_base_id').first()
    if candidate is None:
        raise Document.DoesNotExist
    # Same KB -> Document order as version reception and initial group approval.
    library = KnowledgeBase.objects.select_for_update().get(pk=candidate['knowledge_base_id'])
    document = Document.objects.select_for_update().get(pk=document_id)
    if document.knowledge_base_id != library.pk:
        raise Conflict('Private document scope changed')
    versions = list(DocumentVersion.objects.select_for_update(of=('self',)).filter(
        document=document).order_by('pk'))
    version_ids = {version.pk for version in versions}
    known = set(_known_uploads(DocumentVersion.objects.filter(pk__in=version_ids)).filter(
        source_upload__user_id=subject.pk).values_list('pk', flat=True))
    if not version_ids or known != version_ids:
        # Unknown, mixed and foreign provenance all use the same opaque response.
        raise Document.DoesNotExist
    _operator(actor)
    if library.recovery_content_pending:
        raise PermissionError('Private document unavailable during recovery')
    if (GroupFile.objects.filter(version__document_id=document.pk).exists()
            or FileAssignment.objects.filter(version__document_id=document.pk).exists()):
        raise Conflict('shared_asset_requires_manager')
    if (document.workspace_deleted_at is not None or document.globally_blocked
            or document.workspace_revision != expected_revision):
        raise Conflict('Private document revision changed')
    if DocumentVersion.objects.filter(pk__in=version_ids, deletion_request__isnull=False).exists():
        raise Conflict('Private document governance changed')
    try:
        for version in versions:
            ensure_version_deletable(version.pk)
            current_standard_proof_retention(version.pk)
    except RetentionBlocked:
        raise Conflict('Private deletion blocked by governance') from None
    document.workspace_deleted_at = timezone.now()
    document.globally_blocked = True
    document.workspace_revision += 1
    document.save(update_fields=['workspace_deleted_at', 'globally_blocked', 'workspace_revision'])
    if settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
        from knowledge_graph.deletion import stop_document_extractions
        stop_document_extractions(document)
    from .upload_group_sharing import cancel_pending_for_document
    cancel_pending_for_document(document, subject)
    response = {'document_id': document.pk, 'status': 'deleted',
        'deleted_at': document.workspace_deleted_at.isoformat(),
        'revision': document.workspace_revision, 'replayed': False}
    WorkspaceEvent.objects.create(actor=subject, action='private_document_deletion',
        target_type='document', target_id=document.pk, revision=document.workspace_revision,
        details={'idempotency_key_digest': key_digest, 'request_digest': request_digest,
                 'reason': 'Original uploader deleted a never-shared private document',
                 'response': response})
    return response
