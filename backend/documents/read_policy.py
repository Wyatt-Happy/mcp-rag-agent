"""One version-visibility definition for the UI and database RLS compiler."""
from django.db.models import Q

from .models import DocumentVersion


def workflow_versions(user_id, libraries):
    return DocumentVersion.objects.filter(
        Q(document__created_by_id=user_id,
          document__knowledge_base_id__in=libraries('upload').values('pk'))
        | Q(document__knowledge_base_id__in=libraries('review').values('pk'))
        | Q(document__knowledge_base_id__in=libraries('manage').values('pk')))


def visible_versions(user_id, libraries, action='browse'):
    if action not in {'browse', 'read', 'download', 'export'}:
        return DocumentVersion.objects.none()
    published = Q(status=DocumentVersion.Status.SEARCHABLE,
                  deletion_request__isnull=True,
                  document__knowledge_base_id__in=libraries('read' if action == 'browse' else action).values('pk'))
    if action == 'browse':
        published |= Q(pk__in=workflow_versions(user_id, libraries).values('pk'))
    return DocumentVersion.objects.filter(published)
