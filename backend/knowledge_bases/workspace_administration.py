"""Explicit workspace workflow authority; never changes ordinary content ACL."""
from functools import wraps

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, F

from .models import KnowledgeBase


WORKFLOW_ACTIONS = frozenset({'review', 'manage', 'manage_acl', 'upload'})


def workspace_workflows_enabled():
    return getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True


def workflow_administrator(actor):
    if not workspace_workflows_enabled():
        return None
    from conversation.asset_access import current_session_matches
    from documents.workspace import _available, _subjects
    from identity.administration import current_administrator
    if (not _available() or not current_session_matches(actor)
            or not _subjects(actor).exists()
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        return None
    return current_administrator(actor)


def workflow_libraries(actor, action):
    from .services import visible_to
    if not workspace_workflows_enabled() or action not in WORKFLOW_ACTIONS:
        return visible_to(actor, action)
    from documents.workspace import _available, _subjects
    if not _available():
        return KnowledgeBase.objects.none()
    if workflow_administrator(actor) is None:
        # A user's existing ordinary upload capability remains valid. Old
        # reviewer/manager roles cannot create additional human administrators.
        return visible_to(actor, action) if action == 'upload' else KnowledgeBase.objects.none()
    query = KnowledgeBase.objects.filter(
        Exists(_subjects(actor).filter(administrator_binding__pk=1)),
        ~Exists(KnowledgeBase.objects.filter(recovery_authorization_pending=True)))
    if action != 'manage_acl':
        query = query.filter(recovery_content_pending=False)
    return query.order_by('pk')


def workspace_access_request_supported(request):
    return (request.action in {'read', 'upload'}
            and request.requested_role in {'reader', 'uploader'})


def workspace_original_source_allowed(version, actor, identity_revision):
    """Validate a frozen admin upload source, not an interactive admin session."""
    if (not workspace_workflows_enabled() or type(identity_revision) is not int
            or identity_revision < 1):
        return False
    from documents.models import DocumentVersion
    from documents.workspace import _available, _known_uploads, _security_scope, _subjects
    from identity.administration import current_administrator
    from identity.models import UserDeletion
    if (not _available() or current_administrator(actor) is None
            or UserDeletion.objects.filter(user_id=actor.pk).exists()):
        return False
    subjects = _subjects(actor).filter(identitystate__revision=identity_revision,
                                      administrator_binding__pk=1)
    originals = DocumentVersion.objects.filter(
        pk=version.pk, document_id=version.document_id,
        source_upload_id=version.source_upload_id, sha256=version.sha256, size=version.size,
        source_upload__user_id=actor.pk,
        source_clearance__gte=F('document__knowledge_base__security_level'),
        document__globally_blocked=False, document__workspace_deleted_at__isnull=True,
        document__knowledge_base__recovery_content_pending=False,
        deletion_request__isnull=True,
    ).exclude(status=DocumentVersion.Status.WITHDRAWN).filter(
        Exists(subjects),
        ~Exists(KnowledgeBase.objects.filter(recovery_authorization_pending=True)))
    # Reuse W1's immutable receiving receipt and explicit-denial priority. A
    # creator label or unknown/broken receipt never supplies upload authority.
    return _security_scope(_known_uploads(originals), actor).exists()


def workflow_http_boundary(view):
    """Add current Session admission only to the migrated workspace workflows."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not workspace_workflows_enabled():
            return view(request, *args, **kwargs)
        from documents.workspace_directory import _admit, _read_boundary

        def current_request(request, *args, **kwargs):
            with transaction.atomic():
                _admit(request.user)
                administrator = workflow_administrator(request.user)
                response = view(request, *args, **kwargs)
                _admit(request.user)
                if administrator is not None and workflow_administrator(request.user) is None:
                    raise PermissionError('Workflow administrator changed during request')
                return response
        return _read_boundary(current_request)(request, *args, **kwargs)
    return guarded
