"""Offline, fixed deletion-approval scope locks; never installs database artifacts."""
import hashlib

from django.db.models import BigIntegerField
from django.db.models.expressions import RawSQL

from knowledge_bases.authorization_query import authorized_libraries
from operations.database_roles import _identifier
from .rls_policy import _compiled_query
from .standard_cleanup_policy import _iso_sql, _project_management_sql


def deletion_approval_management_sql(*, schema='public', using='default', policy=False):
    def subject_value(field, variable):
        return (f"NULLIF(pg_catalog.current_setting('mra.deletion_approval.{field}',true),'')::bigint"
                if policy else variable)
    subject = RawSQL(subject_value('subject_id', 'mra_subject'), (), output_field=BigIntegerField())
    identity = RawSQL(subject_value('identity_revision', 'mra_identity'), (), output_field=BigIntegerField())
    factor = RawSQL(subject_value('mfa_revision', 'mra_factor'), (), output_field=BigIntegerField())
    namespace = _identifier(schema)
    library = RawSQL((f'SELECT doc.knowledge_base_id FROM {namespace}.documents_document doc '
        f'JOIN {namespace}.documents_documentversion v ON v.document_id=doc.id WHERE v.id='
        "NULLIF(pg_catalog.current_setting('mra.deletion_approval.version_id',true),'')::bigint")
        if policy else 'mra_library', (), output_field=BigIntegerField())
    queryset = authorized_libraries(subject, 'manage', identity_revision=identity,
        mfa_revision=factor, require_managed=True).filter(pk=library).values('pk')
    return _compiled_query(queryset, schema=schema, using=using, dependencies=set()).replace(
        'STATEMENT_TIMESTAMP()', 'pg_catalog.clock_timestamp()')


def standard_source_scope_lock_sql(namespace):
    """Shared actor -> identity -> complete projects -> source lock prefix."""
    return f"""    mra_library := candidate.library_id;
    SELECT responsible_id INTO responsible FROM {namespace}.identity_managedlocalidentity WHERE user_id=mra_subject;
    PERFORM id FROM {namespace}.auth_user WHERE id IN (mra_subject,responsible) ORDER BY id FOR NO KEY UPDATE;
    PERFORM id FROM {namespace}.identity_identitystate WHERE user_id=mra_subject FOR UPDATE;
    SELECT id,revision,responsible_id INTO factor FROM {namespace}.identity_managedlocalidentity WHERE user_id=mra_subject FOR UPDATE;
    IF NOT FOUND OR factor.revision IS DISTINCT FROM mra_factor OR factor.responsible_id IS DISTINCT FROM responsible THEN
        RAISE EXCEPTION 'deletion_scope_factor_changed' USING ERRCODE='42501';
    END IF;
    SELECT ARRAY(SELECT project_id FROM (SELECT candidate.project_id AS project_id UNION
        SELECT a.project_id FROM {namespace}.documents_projectstandardadoption a
        JOIN {namespace}.documents_standardgovernancerevision r ON r.id=a.standard_revision_id
        WHERE r.version_id=candidate.version_id) scopes ORDER BY project_id) INTO projects;
    PERFORM id FROM {namespace}.knowledge_bases_project WHERE id=ANY(projects) ORDER BY id FOR UPDATE;
    PERFORM id FROM {namespace}.knowledge_bases_knowledgebase WHERE id=mra_library FOR UPDATE;
    PERFORM id FROM {namespace}.documents_document WHERE id=candidate.document_id FOR UPDATE;
    SELECT v.id,v.status,v.object_key,v.sha256,v.size,v.legal_hold,v.retention_until,v.governance_revision,
        doc.knowledge_base_id,k.project_id,k.policy_version INTO target FROM {namespace}.documents_documentversion v
        JOIN {namespace}.documents_document doc ON doc.id=v.document_id
        JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id
        WHERE v.id=candidate.version_id AND v.document_id=candidate.document_id FOR UPDATE OF v;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'deletion_scope_source_changed' USING ERRCODE='42501';
    END IF;
    SELECT ARRAY(SELECT project_id FROM (SELECT target.project_id AS project_id UNION
        SELECT a.project_id FROM {namespace}.documents_projectstandardadoption a
        JOIN {namespace}.documents_standardgovernancerevision r ON r.id=a.standard_revision_id
        WHERE r.version_id=target.id) scopes ORDER BY project_id) INTO fresh_projects;
    IF projects IS DISTINCT FROM fresh_projects OR target.knowledge_base_id IS DISTINCT FROM mra_library
        OR (SELECT count(*) FROM {namespace}.knowledge_bases_project WHERE id=ANY(projects))
            <>pg_catalog.cardinality(projects) THEN
        RAISE EXCEPTION 'deletion_scope_source_changed' USING ERRCODE='42501';
    END IF;
"""


def standard_source_scope_permissions_sql(namespace, management):
    project_authorization = _project_management_sql(namespace, 'p.id', 'mra_subject')
    return f"""    IF NOT EXISTS ({management}) OR EXISTS(SELECT 1 FROM {namespace}.knowledge_bases_project p
        WHERE p.id=ANY(projects) AND p.id<>target.project_id AND NOT ({project_authorization})) THEN
        RAISE EXCEPTION 'deletion_scope_permission_denied' USING ERRCODE='42501';
    END IF;
"""


def standard_source_retention_lock_sql(namespace):
    snapshot = ("pg_catalog.jsonb_build_object('id',rule.id,'version_id',rule.version_id,"
        "'project_id',rule.project_id,'revision',rule.revision,'legal_hold',rule.legal_hold,"
        "'retention_until'," + _iso_sql('rule.retention_until') + ",'updated_by_id',rule.updated_by_id,"
        "'updated_at'," + _iso_sql('rule.updated_at') + ')')
    return f"""    IF target.legal_hold OR target.retention_until>pg_catalog.clock_timestamp() THEN
        RAISE EXCEPTION 'deletion_scope_source_retention' USING ERRCODE='42501';
    END IF;
    FOR rule IN SELECT * FROM {namespace}.documents_standardproofretention WHERE version_id=target.id
        AND project_id=ANY(projects) ORDER BY project_id FOR UPDATE LOOP
        SELECT revision,actor_id,current,created_at INTO rule_event FROM {namespace}.documents_standardproofretentionevent
            WHERE retention_id=rule.id ORDER BY revision DESC LIMIT 1;
        IF NOT FOUND OR rule_event.revision IS DISTINCT FROM rule.revision OR rule_event.actor_id IS DISTINCT FROM rule.updated_by_id
            OR rule_event.created_at IS DISTINCT FROM rule.updated_at
            OR pg_catalog.convert_to(rule_event.current::text,'UTF8')
                IS DISTINCT FROM pg_catalog.convert_to(({snapshot})::text,'UTF8')
            OR rule.legal_hold OR rule.retention_until>pg_catalog.clock_timestamp() THEN
            RAISE EXCEPTION 'deletion_scope_retention_invalid' USING ERRCODE='42501';
        END IF;
        rules_seen := rules_seen+1;
    END LOOP;
    IF EXISTS(SELECT 1 FROM {namespace}.documents_standardgovernancerevision WHERE version_id=target.id)
        AND rules_seen<>pg_catalog.cardinality(projects) THEN
        RAISE EXCEPTION 'deletion_scope_retention_missing' USING ERRCODE='42501';
    END IF;
"""


def deletion_approval_lock_function(*, schema='public', using='default'):
    namespace = _identifier(schema)
    management = deletion_approval_management_sql(schema=schema, using=using)
    body = f"""DECLARE
    mra_subject bigint; mra_identity bigint; mra_factor bigint; mra_library bigint;
    candidate record; target record; factor record; operation record; rule record; rule_event record;
    projects bigint[]; fresh_projects bigint[]; responsible bigint; rules_seen integer := 0;
    authenticated_until timestamptz;
BEGIN
    IF mra_version IS NULL OR mra_version<1 OR mra_revision IS NULL OR mra_revision<1
        OR pg_catalog.current_setting('mra.deletion_approval.version_id',true) IS DISTINCT FROM mra_version::text
        OR pg_catalog.current_setting('mra.deletion_approval.requested_revision',true) IS DISTINCT FROM mra_revision::text
        OR pg_catalog.current_setting('mra.deletion_approval.recovery_locked',true) IS DISTINCT FROM '0'
        OR COALESCE(pg_catalog.current_setting('mra.deletion_approval.subject_id',true),'') !~ '^[1-9][0-9]{{0,18}}$'
        OR COALESCE(pg_catalog.current_setting('mra.deletion_approval.identity_revision',true),'') !~ '^[1-9][0-9]{{0,18}}$'
        OR COALESCE(pg_catalog.current_setting('mra.deletion_approval.mfa_revision',true),'') !~ '^[1-9][0-9]{{0,18}}$'
        OR NULLIF(pg_catalog.current_setting('mra.standard_cleanup.subject_id',true),'') IS NOT NULL THEN
        RAISE EXCEPTION 'deletion_approval_context_invalid' USING ERRCODE='42501';
    END IF;
    mra_subject := pg_catalog.current_setting('mra.deletion_approval.subject_id',true)::bigint;
    mra_identity := pg_catalog.current_setting('mra.deletion_approval.identity_revision',true)::bigint;
    mra_factor := pg_catalog.current_setting('mra.deletion_approval.mfa_revision',true)::bigint;
    authenticated_until := NULLIF(pg_catalog.current_setting('mra.deletion_approval.authenticated_until',true),'')::timestamptz;
    IF authenticated_until IS NULL OR authenticated_until<=pg_catalog.clock_timestamp()
        OR authenticated_until>pg_catalog.clock_timestamp()+interval '65 seconds' THEN
        RAISE EXCEPTION 'deletion_approval_context_expired' USING ERRCODE='42501';
    END IF;
    SELECT v.id AS version_id,v.document_id,k.id AS library_id,k.project_id INTO candidate
        FROM {namespace}.documents_documentversion v JOIN {namespace}.documents_document doc ON doc.id=v.document_id
        JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id WHERE v.id=mra_version;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'deletion_scope_source_changed' USING ERRCODE='42501';
    END IF;
{standard_source_scope_lock_sql(namespace)}
    SELECT id,requested_revision,status INTO operation FROM {namespace}.documents_documentdeletion
        WHERE version_id=target.id FOR UPDATE;
    IF target.governance_revision IS DISTINCT FROM mra_revision AND (
        operation.id IS NULL OR operation.requested_revision IS DISTINCT FROM mra_revision
        OR target.governance_revision<=mra_revision) THEN
        RAISE EXCEPTION 'deletion_approval_revision_changed' USING ERRCODE='42501';
    END IF;
{standard_source_scope_permissions_sql(namespace, management)}
{standard_source_retention_lock_sql(namespace)}
    IF authenticated_until<=pg_catalog.clock_timestamp() THEN
        RAISE EXCEPTION 'deletion_approval_context_expired' USING ERRCODE='42501';
    END IF;
{standard_source_scope_permissions_sql(namespace, management)}
    RETURN target.id;
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_deletion_approval_lock_scope(mra_version bigint,mra_revision bigint) '
        'RETURNS bigint LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO pg_catalog, pg_temp '
        'SET TimeZone TO UTC AS $approval_locks$\n' + body + '\n$approval_locks$;')
    return {'body': body, 'definition': definition, 'sha256': hashlib.sha256(definition.encode()).hexdigest()}
