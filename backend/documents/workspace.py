"""File-version sources for the opt-in workspace; never grants source-library ACL."""
from contextlib import contextmanager
from contextvars import ContextVar

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import EmptyResultSet
from django.db import connections, transaction
from django.db.models import BooleanField, Case, Exists, F, OuterRef, PositiveBigIntegerField, Q, Subquery, Value, When
from django.db.models.functions import Coalesce, Now

from identity.administration import current_administrator
from identity.mfa import guard_managed_identity
from knowledge_bases.authorization_query import _active_expiry
from knowledge_bases.models import (AccessGrant, KnowledgeBase, OrganizationMembership,
                                    ProjectMembership)
from knowledge_bases.services import Conflict
from .models import (Document, DocumentVersion, FileAssignment, GroupDocumentControl,
                     GroupFile, GroupMembership, QuestionExclusion, WorkspaceEvent,
                     WorkspaceGroup, UploadSession)
from .rls_context import document_rls_enabled
from .verification import admitted_upload_source, verified_upload_source


def _available():
    # The existing PG policy only expresses library access. Do not widen it
    # or expose shared files through a second, less restrictive service path.
    return (getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True
            and not document_rls_enabled() and not settings.MCP_RAG_RECOVERY_LOCK)


def _subjects(actor):
    User = get_user_model()
    if not isinstance(actor, User) or type(actor.pk) is not int or actor.pk < 1:
        return User.objects.none()
    query = User.objects.filter(pk=actor.pk, is_active=True, identitystate__revision__gte=1)
    if hasattr(actor, '_identity_revision'):
        revision = actor._identity_revision
        if type(revision) is not int or revision < 1:
            return User.objects.none()
        query = query.filter(identitystate__revision=revision)
    return guard_managed_identity(query, actor)


def _audit(actor, action, *, group=None, version=None, target_type='',
           target_id=None, revision=1, reason=''):
    return WorkspaceEvent.objects.create(
        actor=actor, group=group, version=version, action=action,
        target_type=target_type, target_id=target_id, revision=revision,
        result='allowed', details={'reason': reason} if reason else {})


def _security_scope(query, actor):
    # Absence of an old library grant is not a denial of a new file grant.
    # Explicit denials and expired positive grants retain their old priority.
    library_denials = AccessGrant.objects.filter(
        user_id=actor.pk, knowledge_base_id=OuterRef('document__knowledge_base_id')).filter(
            (Q(denied=True) & _active_expiry()) | Q(denied=False, expires_at__lte=Now()))
    project_denials = ProjectMembership.objects.filter(
        user_id=actor.pk, project_id=OuterRef('document__knowledge_base__project_id')).filter(
            (Q(denied=True) & _active_expiry()) | Q(denied=False, expires_at__lte=Now()))
    organization_denials = OrganizationMembership.objects.filter(
        user_id=actor.pk, denied=True,
        organization_id=OuterRef('document__knowledge_base__project__organization_id')).filter(
            _active_expiry())
    return query.filter(~Exists(library_denials), ~Exists(project_denials),
                        ~Exists(organization_denials))


def _known_upload_filter():
    return verified_upload_source() & (
        Q(source_upload__security_status=UploadSession.SecurityStatus.PASSED)
        | Q(source_upload__security_status=UploadSession.SecurityStatus.NOT_PERFORMED,
            source_upload__error_code='')
    )


def _known_uploads(query):
    return query.filter(_known_upload_filter())


def _published(query):
    from ingestion.publication import publishable_artifacts
    artifacts = publishable_artifacts().filter(
        task__version_id=OuterRef('pk'), source_sha256=OuterRef('sha256'))
    return query.filter(
        admitted_upload_source(),
        status=DocumentVersion.Status.SEARCHABLE,
        document__knowledge_base__published=True,
    ).filter(Exists(artifacts))


_QA_QUERY_TEMPLATE = ContextVar('workspace_qa_query_template', default=None)


class QAQueryTemplate:
    """One reader's unevaluated SQL predicates. No rows or authorization decisions."""

    def __init__(self, actor):
        self.actor = actor
        self.key = self.query = self.projection = None

    def _base(self):
        # Keep current_administrator live: a change of role selects a different
        # predicate. Membership, expiry (SQL Now), revisions, publication,
        # exclusions and group state remain in every executed query.
        actor = self.actor
        revisions = {field: getattr(actor, field) for field in ('pk', '_identity_revision', '_mfa_revision')
                     if hasattr(actor, field)}
        if any(type(value) is not int or value < 1 for value in revisions.values()):
            self.key = self.query = self.projection = None
            return _visible_file_versions(actor, purpose='qa')
        administrator = current_administrator(actor)
        key = (revisions, administrator is not None, settings.LOCAL_MODE)
        if self.query is None or self.key != key:
            self.query = _visible_file_versions(actor, purpose='qa', qa_administrator=administrator)
            self.key = key
            self.projection = None
        return self.query

    def clone(self):
        return self._base().all()

    def _library_ids(self, ids):
        # Compile just the unconstrained automatic scope's integer projection.
        # Always refresh the subject first. A change of role/revision replaces
        # the base and invalidates the statement. Never retain cursor or rows.
        base = self._base()
        using = base.db
        key = (using, tuple(ids))
        if self.projection is None or self.projection[0] != key:
            query = base.filter(document__knowledge_base_id__in=ids).order_by().values_list(
                'document__knowledge_base_id', flat=True).distinct()
            try:
                statement = query.query.get_compiler(using=using).as_sql()
            except EmptyResultSet:
                return set()
            self.projection = key, statement
        # Use Django's cursor on this transaction, including its live query
        # budget and cancellation wrappers. All values stay bound parameters.
        with connections[using].cursor() as cursor:
            cursor.execute(*self.projection[1])
            return {row[0] for row in cursor}


@contextmanager
def reuse_qa_query(actor, *, template=None):
    """Bind only while a reader owns control. Do not hold a token across SSE yields."""
    current = _QA_QUERY_TEMPLATE.get()
    if template is None and current is not None and current.actor is actor:
        yield
        return
    if template is not None and template.actor is not actor:
        raise ValueError('QA query subject changed')
    token = _QA_QUERY_TEMPLATE.set(template or QAQueryTemplate(actor))
    try:
        yield
    finally:
        _QA_QUERY_TEMPLATE.reset(token)


def visible_file_versions(actor, *, purpose='browse'):
    template = _QA_QUERY_TEMPLATE.get()
    if (purpose == 'qa' and template is not None and template.actor is actor
            and _available() and isinstance(actor, get_user_model())):
        return template.clone()
    return _visible_file_versions(actor, purpose=purpose)


def qa_library_ids(actor, ids):
    """Live library coverage for automatic turns without a project selection."""
    template = _QA_QUERY_TEMPLATE.get()
    if (template is not None and template.actor is actor and _available()
            and isinstance(actor, get_user_model()) and ids and all(type(i) is int and i > 0 for i in ids)):
        return template._library_ids(ids)
    return set(visible_file_versions(actor, purpose='qa').filter(
        document__knowledge_base_id__in=ids).values_list('document__knowledge_base_id', flat=True))


def _visible_file_versions(actor, *, purpose='browse', qa_administrator=...):
    if (not _available() or purpose not in {'browse', 'qa', 'manage'}
            or not isinstance(actor, get_user_model())):
        return DocumentVersion.objects.none()
    subjects = _subjects(actor)
    administrator = (qa_administrator if purpose == 'qa' and qa_administrator is not ...
                     else current_administrator(actor))
    query = DocumentVersion.objects.filter(Exists(subjects)).filter(
        ~Exists(KnowledgeBase.objects.filter(recovery_authorization_pending=True)))
    if purpose == 'manage':
        if administrator is None:
            return query.none()
        _audit(administrator, 'manage_files', target_type='originals')
        return query.filter(Exists(subjects.filter(administrator_binding__pk=1)))

    query = query.filter(
        document__globally_blocked=False, document__workspace_deleted_at__isnull=True,
        deletion_request__isnull=True,
        document__knowledge_base__recovery_content_pending=False,
    ).exclude(status=DocumentVersion.Status.WITHDRAWN)
    # An unfinished parse may still be listed for its real uploader. An
    # existing negative security result must close that path immediately.
    from ingestion.models import ParseSecurityCheck
    unsafe = ParseSecurityCheck.objects.filter(version_id=OuterRef('pk')).exclude(
        status='passed', source_sha256=OuterRef('sha256'))
    query = query.filter(~Exists(unsafe))
    # A deliberately unknown historical upload can have an independent admin
    # assignment. A non-null but broken receipt must never become "unknown".
    # source_upload is single-valued. Test its receipt on this same row without
    # repeating the whole user/KB/security predicate in a nested subquery.
    query = query.filter(Q(source_upload__isnull=True) | _known_upload_filter())
    if administrator is not None:
        query = _published(query).filter(
            Exists(subjects.filter(administrator_binding__pk=1)))
    else:
        query = _security_scope(query, actor)
        members = GroupMembership.objects.filter(
            group_id=OuterRef('group_id'), user_id=actor.pk, active=True,
            clearance__gte=OuterRef('version__document__knowledge_base__security_level'),
        ).filter(_active_expiry())
        disabled = GroupDocumentControl.objects.filter(
            group_id=OuterRef('group_id'), document_id=OuterRef('version__document_id'),
            admin_disabled=True)
        group_files = GroupFile.objects.filter(
            version_id=OuterRef('pk'), active=True, hidden=False, group__active=True,
            group__sharing_clearance__gte=OuterRef('document__knowledge_base__security_level'),
        ).filter(_active_expiry()).filter(
            ~Exists(disabled)).filter(Exists(members))
        assignments = FileAssignment.objects.filter(
            version_id=OuterRef('pk'), user_id=actor.pk, active=True,
            clearance__gte=OuterRef('document__knowledge_base__security_level'),
        ).filter(_active_expiry())
        owned = Q(source_upload__user_id=actor.pk,
                  source_clearance__gte=F('document__knowledge_base__security_level'))
        shared = Q(document__sharing_allowed=True) & (
            Exists(assignments)
            | Exists(group_files.filter(origin='admin_assignment'))
            | (Q(source_upload__isnull=False) & Exists(group_files.filter(origin='owner_share'))))
        if purpose == 'qa':
            # Both owners and readers need publication for QA. Admission for
            # browsing still permits an owner's unpublished original.
            query = _published(query.filter(owned | shared))
        else:
            published = _published(query).values('pk')
            query = query.filter(owned | (shared & Q(pk__in=published)))
    if purpose == 'qa':
        excluded = QuestionExclusion.objects.filter(
            user_id=actor.pk, document_id=OuterRef('document_id')).filter(
                Q(excluded=True) | Q(removed=True))
        query = query.filter(~Exists(excluded))
    return query.order_by('pk')


def _with_personal_file_state(query, actor, *, document_field):
    preferences = QuestionExclusion.objects.filter(
        user_id=actor.pk, document_id=OuterRef(document_field))
    company = Exists(GroupFile.objects.filter(version__document_id=OuterRef(document_field))) | Exists(
        FileAssignment.objects.filter(version__document_id=OuterRef(document_field)))
    return query.annotate(
        personal_excluded=Case(When(company, then=Exists(preferences.filter(
            Q(excluded=True) | Q(removed=True)))), default=Exists(preferences.filter(excluded=True)),
            output_field=BooleanField()),
        personal_removed=Case(When(company, then=Value(False)),
            default=Exists(preferences.filter(removed=True)), output_field=BooleanField()),
        personal_revision=Coalesce(Subquery(preferences.values('revision')[:1]), Value(0),
                                  output_field=PositiveBigIntegerField()))


def _has_shared_custody(document_id):
    # Historical shares retain company custody even after the last group removes a file.
    return (GroupFile.objects.filter(version__document_id=document_id).exists()
            or FileAssignment.objects.filter(version__document_id=document_id).exists())


def file_list_details(actor, rows):
    """Adds source, update time and page count to already-authorized file rows.

    A shared file names only a group the viewer can open; the administrator may open every group.
    """
    from ingestion.models import ParseArtifact
    version_ids = [version['id'] for row in rows for version in row['versions']]
    if not version_ids:
        return
    versions = {version.pk: version for version in DocumentVersion.objects.filter(
        pk__in=version_ids).select_related('source_upload')}
    artifacts = {}
    for artifact in ParseArtifact.objects.filter(
            task__version_id__in=version_ids, task__status='done',
            source_sha256=F('task__version__sha256')).select_related('task').order_by('task__version_id', '-pk'):
        artifacts.setdefault(artifact.task.version_id, artifact)
    disabled = GroupDocumentControl.objects.filter(group_id=OuterRef('group_id'),
        document_id=OuterRef('version__document_id'), admin_disabled=True)
    groups = GroupFile.objects.filter(version_id__in=version_ids, active=True, hidden=False,
        group__active=True, version__document__sharing_allowed=True,
        group__sharing_clearance__gte=F('version__document__knowledge_base__security_level')).filter(
            _active_expiry()).filter(~Exists(disabled))
    if current_administrator(actor) is None:
        groups = groups.filter(Exists(GroupMembership.objects.filter(
            group_id=OuterRef('group_id'), user_id=actor.pk, active=True,
            clearance__gte=OuterRef('version__document__knowledge_base__security_level')).filter(_active_expiry())))
    group_sources = {}
    for version_id, group_id, name in groups.order_by('group_id').values_list('version_id', 'group_id', 'group__name'):
        group_sources.setdefault(version_id, {})[group_id] = name
    assigned = set(FileAssignment.objects.filter(version_id__in=version_ids, user_id=actor.pk,
        active=True, clearance__gte=F('version__document__knowledge_base__security_level')).filter(
            _active_expiry()).values_list('version_id', flat=True))
    # Any share or assignment row, even inactive, makes the file a shared asset (private_deletion).
    document_ids = {versions[pk].document_id for pk in version_ids}
    shared_documents = set(GroupFile.objects.filter(version__document_id__in=document_ids).values_list(
        'version__document_id', flat=True)) | set(FileAssignment.objects.filter(
        version__document_id__in=document_ids).values_list('version__document_id', flat=True))
    revisions = dict(Document.objects.filter(pk__in=document_ids).values_list('pk', 'workspace_revision'))
    for row in rows:
        ids = [version['id'] for version in row['versions']]
        own = all(versions[pk].source_upload_id and versions[pk].source_upload.user_id == actor.pk for pk in ids)
        row['can_delete_private_original'] = bool(ids) and own and row['id'] not in shared_documents
        row['document_revision'] = revisions[row['id']]
        uploaded_by_me = any(versions[pk].source_upload_id and versions[pk].source_upload.user_id == actor.pk for pk in ids)
        sources = {pk: name for version_id in ids for pk, name in group_sources.get(version_id, {}).items()}
        row['sources'] = {'uploaded_by_me': uploaded_by_me,
            'groups': [{'id': pk, 'name': sources[pk]} for pk in sorted(sources)],
            'assigned_to_me': bool(assigned.intersection(ids))}
        if uploaded_by_me:
            row['origin'] = {'kind': 'upload', 'name': ''}
        elif sources:
            row['origin'] = {'kind': 'group', 'name': sources[min(sources)]}
        elif assigned.intersection(ids):
            row['origin'] = {'kind': 'assignment', 'name': ''}
        else:
            row['origin'] = {'kind': 'administrator', 'name': ''}
        for version in row['versions']:
            source = versions[version['id']]
            artifact = artifacts.get(version['id'])
            received = source.source_upload.received_at if source.source_upload_id else None
            moment = received or (artifact.created_at if artifact else None)
            count = artifact.processing_record.get('page_count') if artifact and isinstance(
                artifact.processing_record, dict) else None
            version['updated_at'] = moment.isoformat() if moment else None
            version['page_count'] = count if type(count) is int and count > 0 else None


def manageable_groups(actor):
    if not _available():
        return WorkspaceGroup.objects.none()
    subjects = _subjects(actor)
    query = WorkspaceGroup.objects.filter(Exists(subjects)).filter(
        ~Exists(KnowledgeBase.objects.filter(recovery_authorization_pending=True)))
    administrator = current_administrator(actor)
    if administrator is not None:
        _audit(administrator, 'manage_groups', target_type='groups')
        return query.filter(Exists(subjects.filter(administrator_binding__pk=1)), is_system=False).order_by('pk')
    return query.filter(active=True, is_system=False, creator_id=getattr(actor, 'pk', None)).order_by('pk')


def _arguments(expected_revision, reason, *, initial=False):
    if (type(expected_revision) is not int or expected_revision < (0 if initial else 1)
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid workspace confirmation')
    return reason.strip()


def _operator(actor):
    if (not _available()
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        raise PermissionError('Workspace unavailable')
    subject = _subjects(actor).select_for_update(of=('self',)).first()
    if subject is None:
        raise PermissionError('Workspace identity unavailable')
    return subject


def _identifier(value):
    if type(value) is not int or value < 1:
        raise ValueError('Positive workspace identifier required')


def _file_for_management(actor, group_file_id):
    _identifier(group_file_id)
    candidate = GroupFile.objects.filter(pk=group_file_id).values('group_id').first()
    if candidate is None:
        raise PermissionError('Group file unavailable')
    group = WorkspaceGroup.objects.select_for_update().get(pk=candidate['group_id'])
    row = (GroupFile.objects.select_for_update(of=('self',)).select_related('version')
           .get(pk=group_file_id))
    if current_administrator(actor) is None and (
            not group.active or group.is_system or group.creator_id != actor.pk):
        raise PermissionError('Group management unavailable')
    return group, row


def _policy_changed(document_id, group=None):
    Document.objects.filter(pk=document_id).update(workspace_revision=F('workspace_revision') + 1)
    if group is not None:
        WorkspaceGroup.objects.filter(pk=group.pk).update(revision=F('revision') + 1)


@transaction.atomic
def share_file(actor, group_id, version_id, *, expected_revision, reason, owner_only=False):
    if type(owner_only) is not bool:
        raise ValueError('Boolean owner-only sharing required')
    reason = _arguments(expected_revision, reason)
    _identifier(group_id)
    _identifier(version_id)
    subject = _operator(actor)
    group = WorkspaceGroup.objects.select_for_update().filter(pk=group_id, active=True).first()
    if group is None:
        raise PermissionError('Group unavailable')
    administrator = None if owner_only else current_administrator(actor)
    if administrator is None and not (
            owner_only and group.creator_id == subject.pk or GroupMembership.objects.filter(
            group=group, user=subject, active=True).filter(_active_expiry()).exists()):
        raise PermissionError('Group membership required')
    candidate = DocumentVersion.objects.filter(pk=version_id).values(
        'document_id', 'document__knowledge_base_id').first()
    if candidate is None:
        raise PermissionError('Only an eligible original upload can be shared')
    # Private deletion and initial group approval use the same KB -> document
    # boundary. Eligibility must be read after it, before creating a share.
    library = KnowledgeBase.objects.select_for_update().filter(
        pk=candidate['document__knowledge_base_id']).first()
    document = Document.objects.select_for_update().filter(pk=candidate['document_id']).first()
    if library is None or document is None or document.knowledge_base_id != library.pk:
        raise PermissionError('Only an eligible original upload can be shared')
    # Sharing eligibility does not depend on a personal QA exclusion.
    versions = _published(visible_file_versions(actor))
    if administrator is None:
        versions = _known_uploads(versions)
    if owner_only:
        versions = versions.filter(source_upload__user_id=subject.pk,
            source_clearance__gte=F('document__knowledge_base__security_level'))
    versions = versions.filter(
        pk=version_id, document_id=document.pk, document__sharing_allowed=True,
        document__knowledge_base_id=library.pk,
        document__knowledge_base__security_level__lte=group.sharing_clearance)
    version = versions.select_for_update(of=('self',)).select_related('source_upload', 'document').first()
    if version is None or (administrator is None and version.source_upload.user_id != subject.pk):
        raise PermissionError('Only an eligible original upload can be shared')
    if administrator is None and not (
            owner_only and group.creator_id == subject.pk or GroupMembership.objects.filter(
            group=group, user=subject, active=True,
            clearance__gte=version.document.knowledge_base.security_level).filter(_active_expiry()).exists()):
        raise PermissionError('Group clearance insufficient')
    if group.revision != expected_revision:
        raise Conflict('Group revision changed')
    row = GroupFile.objects.select_for_update().filter(group=group, version=version).first()
    if row is not None and row.active:
        raise Conflict('Group file already present')
    origin = 'admin_assignment' if administrator is not None else 'owner_share'
    if row is None:
        row = GroupFile.objects.create(group=group, version=version, added_by=subject,
                                       origin=origin, reason=reason)
    else:
        row.active, row.expires_at = True, None
        row.added_by, row.origin, row.reason = subject, origin, reason
        row.revision += 1
        row.save(update_fields=['active', 'expires_at', 'added_by', 'origin', 'reason', 'revision'])
    _policy_changed(version.document_id, group)
    _audit(subject, 'share_file', group=group, version=version, target_type='group_file',
           target_id=row.pk, revision=row.revision, reason=reason)
    return row


@transaction.atomic
def set_group_file_hidden(actor, group_file_id, *, hidden, expected_revision, reason):
    reason = _arguments(expected_revision, reason)
    if type(hidden) is not bool:
        raise ValueError('Boolean visibility required')
    subject = _operator(actor)
    group, row = _file_for_management(actor, group_file_id)
    if row.revision != expected_revision or not row.active:
        raise Conflict('Group file changed')
    row.hidden, row.reason = hidden, reason
    row.revision += 1
    row.save(update_fields=['hidden', 'reason', 'revision'])
    _policy_changed(row.version.document_id, group)
    _audit(subject, 'set_group_file_hidden', group=group, version=row.version,
           target_type='group_file', target_id=row.pk, revision=row.revision, reason=reason)
    return row


@transaction.atomic
def set_group_file_disabled(actor, group_file_id, *, disabled, expected_revision, reason):
    reason = _arguments(expected_revision, reason, initial=True)
    if type(disabled) is not bool:
        raise ValueError('Boolean administrative control required')
    subject = _operator(actor)
    if current_administrator(actor) is None:
        raise PermissionError('Administrator required')
    group, row = _file_for_management(actor, group_file_id)
    control = GroupDocumentControl.objects.select_for_update().filter(
        group=group, document_id=row.version.document_id).first()
    if expected_revision != (control.revision if control is not None else 0):
        raise Conflict('Administrative control changed')
    if control is None:
        control = GroupDocumentControl.objects.create(
            group=group, document_id=row.version.document_id, changed_by=subject,
            admin_disabled=disabled, reason=reason)
    else:
        control.admin_disabled, control.changed_by, control.reason = disabled, subject, reason
        control.revision += 1
        control.save(update_fields=['admin_disabled', 'changed_by', 'reason', 'revision'])
    _policy_changed(row.version.document_id, group)
    _audit(subject, 'set_group_file_disabled', group=group, version=row.version,
           target_type='group_document_control', target_id=control.pk,
           revision=control.revision, reason=reason)
    return control


@transaction.atomic
def remove_group_file(actor, group_file_id, *, expected_revision, reason):
    reason = _arguments(expected_revision, reason)
    subject = _operator(actor)
    group, row = _file_for_management(actor, group_file_id)
    if row.revision != expected_revision or not row.active:
        raise Conflict('Group file changed')
    row.active, row.reason = False, reason
    row.revision += 1
    row.save(update_fields=['active', 'reason', 'revision'])
    _policy_changed(row.version.document_id, group)
    _audit(subject, 'remove_group_file', group=group, version=row.version,
           target_type='group_file', target_id=row.pk, revision=row.revision, reason=reason)
    return row


@transaction.atomic
def set_question_exclusion(actor, document_id, *, excluded, expected_revision, reason):
    reason = _arguments(expected_revision, reason, initial=True)
    _identifier(document_id)
    if type(excluded) is not bool:
        raise ValueError('Boolean question preference required')
    subject = _operator(actor)
    document = Document.objects.select_for_update().filter(pk=document_id).first()
    if document is None or not visible_file_versions(actor).filter(document_id=document_id).exists():
        raise PermissionError('File unavailable')
    row = QuestionExclusion.objects.select_for_update().filter(user=subject, document=document).first()
    if expected_revision != (row.revision if row is not None else 0):
        raise Conflict('Question preference changed')
    if row is None:
        row = QuestionExclusion.objects.create(user=subject, document=document, excluded=excluded)
    else:
        row.excluded = excluded
        if _has_shared_custody(document.pk):
            row.removed = False
        row.revision += 1
        row.save(update_fields=['excluded', 'removed', 'revision'])
    _audit(subject, 'set_question_exclusion', target_type='question_exclusion',
           target_id=row.pk, revision=row.revision, reason=reason)
    return row


@transaction.atomic
def set_file_removed(actor, document_id, *, removed, expected_revision):
    reason = _arguments(expected_revision, 'Updated personal file removal', initial=True)
    _identifier(document_id)
    if type(removed) is not bool:
        raise ValueError('Boolean personal file state required')
    subject = _operator(actor)
    document = Document.objects.select_for_update().filter(pk=document_id).first()
    if document is None or not visible_file_versions(actor).filter(document_id=document_id).exists():
        raise PermissionError('File unavailable')
    company = _has_shared_custody(document.pk)
    if company and removed:
        raise Conflict('shared_asset_requires_manager')
    row = QuestionExclusion.objects.select_for_update().filter(user=subject, document=document).first()
    if expected_revision != (row.revision if row is not None else 0):
        raise Conflict('Personal file state changed')
    if row is None:
        row = QuestionExclusion.objects.create(user=subject, document=document,
                                              excluded=False, removed=removed)
    else:
        if company:
            row.excluded = row.excluded or row.removed
        row.removed = removed
        row.revision += 1
        row.save(update_fields=['excluded', 'removed', 'revision'])
    _audit(subject, 'set_file_removed', target_type='question_exclusion',
           target_id=row.pk, revision=row.revision, reason=reason)
    return row
