"""Record verified creation identity without inventing proof for old/local runs."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction

from identity.models import IdentityState, ManagedLocalIdentity
from knowledge_bases.models import KnowledgeBase, Project
from .asset_access import library_read_available


def capture_creation_binding(user, knowledge_base_id):
    if not transaction.get_connection().in_atomic_block:
        raise ValueError('Conversation creation binding requires a transaction')
    if not isinstance(user, get_user_model()):
        raise PermissionError('Conversation creation identity unavailable')
    # Non-key updates (including is_active) still serialize. FK checks by
    # project/ACL audit inserts need KEY SHARE and must not wait on this lock.
    subject = get_user_model().objects.select_for_update(no_key=True).filter(pk=user.pk, is_active=True).first()
    if subject is None:
        raise PermissionError('Conversation creation identity unavailable')
    state = IdentityState.objects.select_for_update().filter(user_id=subject.pk).first()
    factor = ManagedLocalIdentity.objects.select_for_update().filter(user_id=subject.pk).first()
    identity_revision = getattr(user, '_identity_revision', None)
    mfa_revision = getattr(user, '_mfa_revision', None)
    verified = (type(identity_revision) is int and identity_revision > 0
                and type(mfa_revision) is int and mfa_revision > 0
                and state is not None and state.revision == identity_revision
                and factor is not None and factor.revision == mfa_revision)
    # Existing local development calls have no authenticated session proof.
    # Keep that absence explicit; never copy today's revisions into history.
    if not verified:
        if settings.LOCAL_MODE and (
                identity_revision is None and mfa_revision is None
                or factor is None and mfa_revision is None
                and type(identity_revision) is int and identity_revision > 0
                and state is not None and state.revision == identity_revision):
            return {}
        raise PermissionError('Conversation creation identity unavailable')
    project_id = KnowledgeBase.objects.filter(pk=knowledge_base_id).values_list('project_id', flat=True).first()
    project = Project.objects.select_for_update().filter(pk=project_id).first()
    library = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).first()
    if (project is None or library is None or library.project_id != project.pk
            or not library_read_available(user, library.pk)):
        raise PermissionError('Conversation creation scope unavailable')
    return {'subject_id': subject.pk, 'identity_revision': state.revision,
            'mfa_revision': factor.revision, 'organization_id': project.organization_id,
            'project_id': library.project_id, 'knowledge_base_id': library.pk,
            'policy_version': library.policy_version}
