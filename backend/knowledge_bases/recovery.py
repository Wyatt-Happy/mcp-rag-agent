"""Restrictive recovery quarantine; ordinary grants cannot release it."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from .models import AccessChange, KnowledgeBase


def recovery_operator(actor):
    """Fresh operator truth; callers must hold a database transaction."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('Recovery operator check requires a transaction')
    actor = get_user_model().objects.select_for_update().filter(
        pk=getattr(actor, 'pk', None), is_active=True).first()
    if actor is None or not actor.has_perm('knowledge_bases.quarantine_recovery'):
        raise PermissionDenied('Recovery operator permission is required')
    return actor


@transaction.atomic
def quarantine_recovered_library(actor, library_id, *, authorization_unknown, content_unknown, reason):
    if (type(library_id) is not int or library_id < 1 or type(authorization_unknown) is not bool
            or type(content_unknown) is not bool or not (authorization_unknown or content_unknown)
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid recovery quarantine')
    if not settings.MCP_RAG_RECOVERY_LOCK:
        raise PermissionDenied('Offline recovery operator and recovery lock are required')
    # Re-read identity and permission truth; callers may hold a stale user
    # instance with Django's permission cache populated before revocation.
    actor = recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    changed = (authorization_unknown and not library.recovery_authorization_pending
               or content_unknown and not library.recovery_content_pending)
    library.recovery_authorization_pending |= authorization_unknown
    library.recovery_content_pending |= content_unknown
    if changed:
        library.policy_version += 1
        library.save(update_fields=['recovery_authorization_pending', 'recovery_content_pending', 'policy_version'])
        AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=actor.pk,
            policy_version=library.policy_version, action='recovery_hold', details={
                'authorization_unknown': library.recovery_authorization_pending,
                'content_unknown': library.recovery_content_pending, 'reason': reason.strip()})
    from ingestion.services import cancel_recovered_library_tasks
    cancel_recovered_library_tasks(library.pk)
    return library
