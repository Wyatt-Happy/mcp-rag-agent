"""Bounded, current-admin impact counts before a global original action."""
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from identity.administration_views import require_workspace_administrator
from knowledge_bases.authorization_query import _active_expiry
from .models import Document, DocumentVersion, FileAssignment, GroupFile
from .workspace import _audit
from .workspace_directory import _read_boundary


def _impact(document_id):
    document = Document.objects.filter(pk=document_id).first()
    if document is None:
        return None
    # Counts describe current active, unexpired relations, not recipients,
    # downloaded copies, physical cleanup, or an authorization grant.
    groups = GroupFile.objects.filter(version__document_id=document_id,
        active=True, group__active=True).filter(_active_expiry())
    assignments = FileAssignment.objects.filter(version__document_id=document_id,
        active=True).filter(_active_expiry())
    return {
        'document_id': document.pk,
        'revision': document.workspace_revision,
        'version_count': DocumentVersion.objects.filter(document_id=document_id).count(),
        'active_group_count': groups.values('group_id').distinct().count(),
        'active_assignment_count': assignments.count(),
    }


@_read_boundary
@require_GET
def document_moderation_summary(request, pk):
    require_workspace_administrator(request.user)
    if request.GET or request.body:
        raise ValueError('Moderation summary accepts no parameters')
    result = _impact(pk)
    if result is None:
        return JsonResponse({'detail': 'Document unavailable'}, status=404)
    _audit(request.user, 'read_moderation_impact', target_type='document',
           target_id=pk, revision=result['revision'])
    require_workspace_administrator(request.user)
    if _impact(pk) != result:
        raise PermissionError('Original relations changed during read')
    require_workspace_administrator(request.user)
    return JsonResponse(result)
