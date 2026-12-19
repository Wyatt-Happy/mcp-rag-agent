"""Validate creation provenance separately from current content permission."""
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Choices, JSONField

from identity.mfa import guard_managed_identity
from knowledge_bases.services import visible_to

from .models import ConversationRun
from .automatic_scope import automatic_scope_available, run_library_ids


CREATION_BINDING_FIELDS = (
    'subject_id', 'identity_revision', 'mfa_revision', 'organization_id',
    'project_id', 'knowledge_base_id', 'policy_version',
)


def conversation_asset_guards_enabled():
    return not settings.LOCAL_MODE or getattr(settings, 'MCP_RAG_CONVERSATION_ASSET_GUARDS_ENABLED', False)


def current_session_matches(user):
    if (not isinstance(user, get_user_model()) or not user.is_active
            or type(getattr(user, '_identity_revision', None)) is not int or user._identity_revision < 1
            or type(getattr(user, '_mfa_revision', None)) is not int or user._mfa_revision < 1):
        return False
    query = get_user_model().objects.filter(
        pk=user.pk, is_active=True, identitystate__revision=user._identity_revision,
        managedlocalidentity__revision=user._mfa_revision)
    return guard_managed_identity(query, user).exists()


def library_read_available(user, library_id, *, policy_version=None):
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        from documents.workspace import visible_file_versions
        query = visible_file_versions(user, purpose='qa').filter(
            document__knowledge_base_id=library_id)
        if policy_version is not None:
            query = query.filter(document__knowledge_base__policy_version=policy_version)
    else:
        query = visible_to(user, 'read').filter(pk=library_id)
        if policy_version is not None:
            query = query.filter(policy_version=policy_version)
    return query.exists()


def workspace_history_session(user):
    from documents.workspace import _available, _subjects
    return (isinstance(user, get_user_model()) and _available()
            and _subjects(user).exists()
            and (not conversation_asset_guards_enabled() or current_session_matches(user)))


def _snapshot_field_matches(field, previous, current):
    if isinstance(field, JSONField):
        try:
            # Python treats True == 1 == 1.0. JSON provenance and content must
            # preserve these distinct input types, including nested values.
            return json.dumps(previous, sort_keys=True, separators=(',', ':'), allow_nan=False) == json.dumps(
                current, sort_keys=True, separators=(',', ':'), allow_nan=False)
        except (ValueError, TypeError, RecursionError):
            return False
    # Django assigns Choices members before save and returns their scalar
    # value after a DB read. Normalize only this declared ORM representation.
    previous = previous.value if isinstance(previous, Choices) else previous
    current = current.value if isinstance(current, Choices) else current
    return type(previous) is type(current) and previous == current


def _current_run_snapshot(run):
    """Reject stale content rather than authorize a new row for an old caller."""
    if not isinstance(run, ConversationRun) or type(run.pk) is not int or run.pk < 1:
        return None
    try:
        run_library_ids(run)
    except (ValueError, TypeError, PermissionError):
        return None
    current = ConversationRun.objects.select_related(
        'conversation__knowledge_base__project').filter(pk=run.pk).first()
    if current is None or any(
            not _snapshot_field_matches(field, getattr(run, field.attname), getattr(current, field.attname))
            for field in ConversationRun._meta.concrete_fields
            if field.attname != 'last_event_sequence'):
        return None
    try:
        run_library_ids(current)
    except (ValueError, TypeError, PermissionError):
        return None
    # The event counter advances independently while a worker uses the same
    # frozen input. All content/provenance/state fields above must still agree.
    previous_parent = run.conversation
    current_parent = current.conversation
    if (current_parent.deleted_at is not None or previous_parent.deleted_at is not None
            or previous_parent.owner_id != current_parent.owner_id
            or previous_parent.knowledge_base_id != current_parent.knowledge_base_id):
        return None
    if current.scope_mode == 'single' and (
            previous_parent.knowledge_base.project_id != current_parent.knowledge_base.project_id
            or previous_parent.knowledge_base.project.organization_id
            != current_parent.knowledge_base.project.organization_id):
        return None
    return current


def _binding_matches_current(user, run):
    try:
        run_library_ids(run)
    except (ValueError, TypeError, PermissionError):
        return False
    if run.scope_mode == 'auto':
        return automatic_scope_available(user, run)
    binding = run.creation_binding
    if (not isinstance(user, get_user_model()) or not user.is_active
            or not isinstance(binding, dict) or set(binding) != set(CREATION_BINDING_FIELDS)
            or any(type(binding[key]) is not int or not 0 < binding[key] < 2**63
                   for key in CREATION_BINDING_FIELDS)):
        return False
    conversation = run.conversation
    library = conversation.knowledge_base
    if (user.pk != conversation.owner_id or binding['subject_id'] != conversation.owner_id
            or binding['knowledge_base_id'] != conversation.knowledge_base_id
            or binding['project_id'] != library.project_id
            or binding['organization_id'] != library.project.organization_id
            or binding['policy_version'] != run.policy_version):
        return False
    # Active work is tied to the original session. Completed history instead
    # uses today's valid session and ACL, without rewriting its old proof.
    if run.status in {'queued', 'running', 'awaiting_input'} and (
            type(getattr(user, '_identity_revision', None)) is not int
            or type(getattr(user, '_mfa_revision', None)) is not int
            or user._identity_revision != binding['identity_revision']
            or user._mfa_revision != binding['mfa_revision']
            or library.policy_version != binding['policy_version']):
        return False
    return current_session_matches(user) and library_read_available(user, library.pk)


def run_binding_matches(user, run):
    current = _current_run_snapshot(run)
    return current is not None and _binding_matches_current(user, current)


def _is_web_citation(citation):
    from urllib.parse import urlsplit

    if (not isinstance(citation, dict) or citation.get('kind') != 'web'
            or set(citation) - {'kind', 'chunk_id', 'title', 'url', 'snippet', 'locator', 'supported_claims', 'task_id'}
            or not isinstance(citation.get('chunk_id'), str) or not citation['chunk_id'].startswith('web:')
            or not isinstance(citation.get('title'), str) or not isinstance(citation.get('snippet'), str)
            or not isinstance(citation.get('url'), str) or citation.get('locator') != {'url': citation['url']}):
        return False
    try:
        origin = urlsplit(citation['url'])
        return origin.scheme in {'http', 'https'} and bool(origin.hostname) and origin.username is None
    except ValueError:
        return False


def run_sources_known(run, *, allow_pending=False):
    ids = run.source_version_ids
    if run.source_state == 'pending':
        return (allow_pending and run.status in {'queued', 'running'} and ids is None
                and not run.answer and run.citations == [] and run.standard_source_contexts == {})
    if (not isinstance(ids, list) or any(type(value) is not int or value < 1 for value in ids)
            or len(set(ids)) != len(ids)):
        return False
    return (run.source_state == 'empty' and ids == [] and isinstance(run.citations, list)
            and all(_is_web_citation(item) for item in run.citations)
            and run.standard_source_contexts == {}
            or run.source_state == 'bound' and bool(ids))


def run_content_available(user, run, *, allow_pending=False):
    current = _current_run_snapshot(run)
    if (current is None or current.content_retired_at is not None
            # sources_available below performs the same full automatic binding
            # and current scope check. Run it once at its later read point.
            or current.scope_mode != 'auto' and not _binding_matches_current(user, current)
            or not run_sources_known(current, allow_pending=allow_pending)):
        return False
    # Keep the existing current-version and standard applicability proof;
    # a structurally valid source list alone is not content authorization.
    from .deletion import sources_available
    return sources_available(current, user=user)
