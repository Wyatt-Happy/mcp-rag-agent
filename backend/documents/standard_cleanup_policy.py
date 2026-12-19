"""Offline fixed erasure artifacts for an isolated, authenticated cleanup pilot."""
import hashlib

from django.db.models import BigIntegerField
from django.db.models.expressions import RawSQL

from knowledge_bases.authorization_query import authorized_libraries
from operations.database_roles import DatabaseRoleError, _identifier
from .rls_policy import READ_POLICY_COLUMNS, _compiled_query
from .standard_cleanup_approval import (
    STANDARD_CLEANUP_APPROVAL_COLUMNS, cleanup_continuation_inventory_sql,
    cleanup_current_approval_lock_sql, cleanup_current_approval_sql, cleanup_notice_approval_sql,
    cleanup_original_receipt_approval_sql, cleanup_projection_approval_sql,
    cleanup_receipt_policy_sql, cleanup_receipt_selection_sql,
)


STANDARD_CLEANUP_TABLES = (
    'documents_standardgovernancerevision', 'documents_projectstandardadoption',
    'documents_standardproofprojection', 'documents_standardproofretirement',
)
STANDARD_CLEANUP_UPDATE_COLUMNS = {
    'auth_user': ('id',), 'identity_identitystate': ('id',), 'identity_managedlocalidentity': ('id',),
    'knowledge_bases_project': ('id',), 'knowledge_bases_knowledgebase': ('id',),
    'documents_document': ('id',), 'documents_documentversion': ('id',),
    'documents_documentdeletion': ('id',), 'documents_standardproofretention': ('id',),
    'documents_standardgovernancerevision': ('source_snapshot', 'proposed_standard', 'approved_snapshot',
        'reason', 'decision_reason', 'revocation_reason', 'retired_at'),
    'documents_projectstandardadoption': ('project_snapshot', 'reason', 'decision_reason', 'revocation_reason', 'retired_at'),
    'documents_standardproofprojection': ('canonical_text', 'retired_at'),
    'documents_documentevent': ('payload',),
}
STANDARD_CLEANUP_RECEIPT_COLUMNS = (
    'version_id', 'deletion_id', 'deletion_revision', 'actor_id', 'retired_at',
    'result', 'manifest', 'manifest_sha256', 'manifest_encoding',
)
STANDARD_CLEANUP_CONTEXT_KEYS = tuple('mra.standard_cleanup.' + name for name in (
    'subject_id', 'identity_revision', 'mfa_revision', 'deletion_id', 'deletion_revision',
    'version_id', 'recovery_locked', 'authenticated_until',
))


def _iso_sql(column):
    return (f"CASE WHEN {column} IS NULL THEN NULL ELSE pg_catalog.to_char({column} AT TIME ZONE 'UTC',"
            f"'YYYY-MM-DD\"T\"HH24:MI:SS') || CASE WHEN {column}=pg_catalog.date_trunc('second',{column}) "
            f"THEN '' ELSE '.' || pg_catalog.to_char({column} AT TIME ZONE 'UTC','US') END || '+00:00' END")


def _sha_sql(expression):
    return f"pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(({expression})::text,'UTF8')),'hex')"


def standard_cleanup_select_columns():
    """Explicit payload columns plus shared authorization dependencies."""
    return {**{table: columns for table, columns in READ_POLICY_COLUMNS.items() if table != 'ingestion_contentchunk'},
        'knowledge_bases_knowledgebase': (*READ_POLICY_COLUMNS['knowledge_bases_knowledgebase'], 'policy_version'),
        'knowledge_bases_project': (*READ_POLICY_COLUMNS['knowledge_bases_project'], 'security_level'),
        'documents_documentversion': ('id', 'document_id', 'status', 'object_key', 'sha256', 'size',
                                     'legal_hold', 'retention_until'),
        'documents_documentdeletion': ('id', 'version_id', 'requested_by_id', 'identity_revision',
            'mfa_revision', 'requested_revision', 'policy_version', 'status', 'source_key', 'source_sha256',
            'source_size', 'requested_at', 'reason'),
        'documents_documentdeletionapproval': STANDARD_CLEANUP_APPROVAL_COLUMNS,
        'documents_standardgovernancerevision': ('id', 'version_id', 'source_sha256', 'source_snapshot',
            'source_metadata_sha256', 'proposed_standard', 'proposed_standard_sha256', 'approved_snapshot',
            'approved_metadata_sha256', 'reason', 'decision_reason', 'revocation_reason', 'record_revision', 'retired_at',
            'requested_by_id', 'expected_source_revision', 'status', 'applied_revision', 'decided_by_id',
            'decided_at', 'revoked_by_id', 'revoked_at', 'created_at'),
        'documents_projectstandardadoption': ('id', 'standard_revision_id', 'project_id', 'requested_by_id',
            'source_sha256', 'standard_metadata_sha256', 'project_snapshot', 'scope_sha256', 'purpose_code',
            'region_code', 'valid_from', 'valid_to', 'reason', 'decision_reason', 'revocation_reason', 'record_revision', 'retired_at',
            'status', 'decided_by_id', 'decided_at', 'revoked_by_id', 'revoked_at', 'created_at'),
        'documents_standardproofprojection': ('id', 'standard_revision_id', 'adoption_id', 'record_revision', 'kind',
            'origin', 'canonical_text', 'sha256', 'encoding', 'schema_version', 'deletion_id', 'deletion_revision', 'retired_at',
            'generated_by_id', 'generated_at'),
        'documents_standardproofretention': ('id', 'version_id', 'project_id', 'revision', 'legal_hold',
            'retention_until', 'updated_by_id', 'updated_at'),
        'documents_standardproofretentionevent': ('id', 'retention_id', 'revision', 'actor_id', 'current', 'created_at'),
        'documents_standardproofretirement': ('id', *STANDARD_CLEANUP_RECEIPT_COLUMNS),
        'documents_documentevent': ('id', 'version_id', 'event_type', 'event_key', 'payload'),
    }


def _context_int_sql(name):
    raw = f"pg_catalog.current_setting('mra.standard_cleanup.{name}',true)"
    return (f"CASE WHEN COALESCE({raw},'') ~ '^[1-9][0-9]{{0,18}}$' THEN CASE WHEN {raw}::numeric"
            f"<=9223372036854775807 THEN {raw}::bigint ELSE NULL END ELSE NULL END")


def _project_management_sql(namespace, project, subject):
    return f"""EXISTS(SELECT 1 FROM {namespace}.knowledge_bases_project scope_project WHERE scope_project.id={project}
        AND EXISTS(SELECT 1 FROM {namespace}.knowledge_bases_projectmembership m WHERE m.user_id={subject}
            AND m.project_id=scope_project.id AND NOT m.denied AND m.clearance>=scope_project.security_level
            AND (m.expires_at IS NULL OR m.expires_at>pg_catalog.clock_timestamp()) AND (
                NOT m.scoped_actions AND m.role='manager' OR m.scoped_actions AND EXISTS(
                    SELECT 1 FROM {namespace}.knowledge_bases_projectactiongrant g WHERE g.user_id={subject}
                    AND g.project_id=scope_project.id AND g.action='manage' AND g.clearance>=scope_project.security_level
                    AND (g.expires_at IS NULL OR g.expires_at>pg_catalog.clock_timestamp()))))
        AND NOT EXISTS(SELECT 1 FROM {namespace}.knowledge_bases_projectmembership m WHERE m.user_id={subject} AND m.project_id=scope_project.id
            AND (m.denied AND (m.expires_at IS NULL OR m.expires_at>pg_catalog.clock_timestamp())
                OR NOT m.denied AND m.expires_at<=pg_catalog.clock_timestamp()))
        AND NOT EXISTS(SELECT 1 FROM {namespace}.knowledge_bases_organizationmembership m WHERE m.user_id={subject}
            AND m.organization_id=scope_project.organization_id AND m.denied
            AND (m.expires_at IS NULL OR m.expires_at>pg_catalog.clock_timestamp())))"""


def _management_sql(*, schema, using, policy=False):
    dependencies = set()
    namespace = _identifier(schema)
    subject = RawSQL(_context_int_sql('subject_id') if policy else 'mra_subject', (), output_field=BigIntegerField())
    revision = RawSQL(_context_int_sql('identity_revision') if policy else 'mra_identity', (), output_field=BigIntegerField())
    factor = RawSQL(_context_int_sql('mfa_revision') if policy else 'mra_factor', (), output_field=BigIntegerField())
    library = RawSQL((f'SELECT doc.knowledge_base_id FROM {namespace}.documents_document doc '
        f'JOIN {namespace}.documents_documentversion v ON v.document_id=doc.id WHERE v.id='
        + _context_int_sql('version_id')) if policy else 'mra_library', (), output_field=BigIntegerField())
    query = authorized_libraries(subject, 'manage', identity_revision=revision,
        mfa_revision=factor, require_managed=True).filter(pk=library).values('pk')
    statement = _compiled_query(query, schema=schema, using=using, dependencies=dependencies)
    # This fixed procedure must re-evaluate expiry after any lock wait.
    statement = statement.replace('STATEMENT_TIMESTAMP()', 'pg_catalog.clock_timestamp()')
    if dependencies - standard_cleanup_select_columns().keys():
        raise DatabaseRoleError('standard_cleanup_dependency_unknown')
    return statement


def _notification_control_sql(namespace, *, retirement=None, maximum='mra_revision', retired=False):
    payload = 'notice.payload'
    shapes = []
    for kind, required, optional, values in (
        ('document.version.received', ['version_id','knowledge_base_id','sha256','object_key'], ['process_overrides'],
         "notice.payload->'version_id'=pg_catalog.to_jsonb(target.id) AND "
         "notice.payload->'knowledge_base_id'=pg_catalog.to_jsonb(mra_library) AND "
         "notice.payload->>'sha256'=target.sha256 AND notice.payload->>'object_key'=target.object_key AND "
         "(NOT notice.payload?'process_overrides' OR pg_catalog.jsonb_typeof(notice.payload->'process_overrides')='object')"),
        ('document.version.delete_core', ['version_id','request_revision','actor_id','policy_version'], [],
         cleanup_notice_approval_sql(namespace, retirement=retirement, maximum=maximum, retired=retired)),
        ('document_governance', ['actor_id','revision','retention_until','legal_hold'], [],
         "pg_catalog.jsonb_typeof(notice.payload->'legal_hold')='boolean' AND "
         "(notice.payload->'retention_until'='null'::jsonb OR pg_catalog.jsonb_typeof(notice.payload->'retention_until')='string')"),
        ('document_governance', ['revision','legal_hold','version_id','actor_id','domain','record_id',
                                'record_revision','operation','projection_invalidation_required'], [],
         "notice.payload->'version_id'=pg_catalog.to_jsonb(target.id) AND "
         "pg_catalog.jsonb_typeof(notice.payload->'legal_hold')='boolean' AND "
         "pg_catalog.jsonb_typeof(notice.payload->'projection_invalidation_required')='boolean' AND "
         "notice.payload->>'domain' IN ('standard-revision','standard-adoption') AND "
         "notice.payload->>'operation' IN ('request','approve','reject','revoke')"),
    ):
        keys = ','.join("'" + key + "'" for key in required)
        allowed = ','.join("'" + key + "'" for key in [*required, *optional, 'reason'])
        shapes.append(f"(notice.event_type='{kind}' AND {payload}?&ARRAY[{keys}] AND "
                      f"{payload}-ARRAY[{allowed}]='{{}}'::jsonb AND ({values}))")
    integers = []
    for field in ('version_id','knowledge_base_id','request_revision','actor_id','policy_version','revision','record_id','record_revision'):
        integers.append(f"(NOT {payload}?'{field}' OR CASE WHEN pg_catalog.jsonb_typeof({payload}->'{field}')='number' "
            f"AND {payload}->>'{field}' ~ '^[1-9][0-9]{{0,18}}$' THEN ({payload}->>'{field}')::numeric<=9223372036854775807 ELSE false END)")
    return ('pg_catalog.jsonb_typeof(notice.payload)=\'object\' AND (' + ' OR '.join(shapes) + ') AND '
            + ' AND '.join(integers) + " AND (NOT notice.payload?'reason' OR notice.payload->'reason'='null'::jsonb "
            "OR pg_catalog.jsonb_typeof(notice.payload->'reason')='string' AND pg_catalog.length(notice.payload->>'reason')<=500)")


def _skeleton_sha_sql(table, alias):
    names = [name for name in standard_cleanup_select_columns()[table]
             if name not in STANDARD_CLEANUP_UPDATE_COLUMNS[table]]
    return _sha_sql('pg_catalog.jsonb_build_object(' + ','.join(
        "'" + name + "'," + alias + '.' + name for name in names) + ')')


def standard_proof_cleanup_function(*, schema='public', using='default'):
    from .deletion_approval_policy import (
        standard_source_scope_lock_sql, standard_source_scope_permissions_sql,
    )
    namespace = _identifier(schema)
    management = _management_sql(schema=schema, using=using)
    columns = standard_cleanup_select_columns()
    operation_columns = ','.join(columns['documents_documentdeletion'])
    revision_columns = ','.join(columns['documents_standardgovernancerevision'])
    adoption_columns = ','.join('a.' + name for name in columns['documents_projectstandardadoption'])
    projection_columns = ','.join('p.' + name for name in columns['documents_standardproofprojection'])
    project_authorization = _project_management_sql(namespace, 'p.id', 'mra_subject')
    adoption_scope = ("pg_catalog.jsonb_build_object('standard_revision_id',a.standard_revision_id,"
        "'project_id',a.project_id,'requested_by_id',a.requested_by_id,'source_sha256',a.source_sha256,"
        "'standard_metadata_sha256',a.standard_metadata_sha256,'project',a.project_snapshot,"
        "'purpose_code',a.purpose_code,'region_code',a.region_code,'valid_from'," + _iso_sql('a.valid_from') +
        ",'valid_to'," + _iso_sql('a.valid_to') + ",'reason',a.reason)")
    rule_snapshot = ("pg_catalog.jsonb_build_object('id',rule.id,'version_id',rule.version_id,"
        "'project_id',rule.project_id,'revision',rule.revision,'legal_hold',rule.legal_hold,"
        "'retention_until'," + _iso_sql('rule.retention_until') + ",'updated_by_id',rule.updated_by_id,"
        "'updated_at'," + _iso_sql('rule.updated_at') + ')')
    body = f"""DECLARE
    mra_subject bigint; mra_identity bigint; mra_factor bigint; mra_library bigint;
    operation record; target record; factor record; rule record; proof record; asset record; notice record;
    receipt record; candidate record; rule_event record; approval record;
    projects bigint[]; fresh_projects bigint[]; responsible bigint;
    payload jsonb; expected_digest text; manifest jsonb;
    revisions jsonb := '[]'; adoptions jsonb := '[]'; projections jsonb := '[]'; notifications jsonb := '[]';
    rules jsonb := '[]'; fields jsonb; stamp timestamptz; authenticated_until timestamptz; receipt_id bigint;
BEGIN
    IF mra_deletion IS NULL OR mra_revision IS NULL OR mra_deletion<1 OR mra_revision<1
        OR pg_catalog.current_setting('mra.standard_cleanup.recovery_locked',true) IS DISTINCT FROM '0'
        OR pg_catalog.current_setting('mra.standard_cleanup.deletion_id',true) IS DISTINCT FROM mra_deletion::text
        OR pg_catalog.current_setting('mra.standard_cleanup.deletion_revision',true) IS DISTINCT FROM mra_revision::text
        OR COALESCE(pg_catalog.current_setting('mra.standard_cleanup.subject_id',true),'') !~ '^[1-9][0-9]{{0,18}}$'
        OR COALESCE(pg_catalog.current_setting('mra.standard_cleanup.identity_revision',true),'') !~ '^[1-9][0-9]{{0,18}}$'
        OR COALESCE(pg_catalog.current_setting('mra.standard_cleanup.mfa_revision',true),'') !~ '^[1-9][0-9]{{0,18}}$'
        OR pg_catalog.current_setting('mra.standard_cleanup.authenticated_until',true) IS NULL THEN
        RAISE EXCEPTION 'standard_cleanup_context_invalid' USING ERRCODE='42501';
    END IF;
    mra_subject := pg_catalog.current_setting('mra.standard_cleanup.subject_id',true)::bigint;
    mra_identity := pg_catalog.current_setting('mra.standard_cleanup.identity_revision',true)::bigint;
    mra_factor := pg_catalog.current_setting('mra.standard_cleanup.mfa_revision',true)::bigint;
    authenticated_until := pg_catalog.current_setting('mra.standard_cleanup.authenticated_until',true)::timestamptz;
    IF authenticated_until<=pg_catalog.clock_timestamp()
        OR authenticated_until>pg_catalog.clock_timestamp()+interval '65 seconds' THEN
        RAISE EXCEPTION 'standard_cleanup_context_expired' USING ERRCODE='42501';
    END IF;
    SELECT d.version_id,d.requested_by_id,v.document_id,k.id AS library_id,k.project_id INTO candidate
        FROM {namespace}.documents_documentdeletion d JOIN {namespace}.documents_documentversion v ON v.id=d.version_id
        JOIN {namespace}.documents_document doc ON doc.id=v.document_id
        JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id WHERE d.id=mra_deletion;
    IF NOT FOUND OR candidate.requested_by_id IS DISTINCT FROM mra_subject
        OR pg_catalog.current_setting('mra.standard_cleanup.version_id',true) IS DISTINCT FROM candidate.version_id::text THEN
        RAISE EXCEPTION 'standard_cleanup_operation_invalid' USING ERRCODE='42501';
    END IF;
{standard_source_scope_lock_sql(namespace)}
    SELECT {operation_columns} INTO operation FROM {namespace}.documents_documentdeletion WHERE id=mra_deletion FOR UPDATE;
{cleanup_current_approval_lock_sql(namespace)}
    IF projects IS DISTINCT FROM fresh_projects OR target.knowledge_base_id IS DISTINCT FROM mra_library
        OR operation.version_id IS DISTINCT FROM target.id OR operation.requested_by_id IS DISTINCT FROM mra_subject
        OR operation.identity_revision IS DISTINCT FROM mra_identity OR operation.requested_revision IS DISTINCT FROM mra_revision
        OR operation.mfa_revision IS DISTINCT FROM mra_factor
        OR operation.policy_version IS DISTINCT FROM target.policy_version OR operation.status NOT IN ('pending','blocked')
        OR target.status IS DISTINCT FROM 'withdrawn' OR target.object_key IS DISTINCT FROM operation.source_key
        OR target.sha256 IS DISTINCT FROM operation.source_sha256 OR target.size IS DISTINCT FROM operation.source_size
        OR NOT EXISTS ({management}) THEN
        RAISE EXCEPTION 'standard_cleanup_approval_changed' USING ERRCODE='42501';
    END IF;
    IF EXISTS(SELECT 1 FROM {namespace}.knowledge_bases_project p WHERE p.id=ANY(projects)
        AND p.id<>target.project_id AND NOT ({project_authorization})) THEN
        RAISE EXCEPTION 'standard_cleanup_project_denied' USING ERRCODE='42501';
    END IF;
    IF target.legal_hold OR target.retention_until>pg_catalog.clock_timestamp() THEN
        RAISE EXCEPTION 'standard_cleanup_source_retention' USING ERRCODE='42501';
    END IF;
    FOR rule IN SELECT * FROM {namespace}.documents_standardproofretention WHERE version_id=target.id
        AND project_id=ANY(projects) ORDER BY project_id FOR UPDATE LOOP
        SELECT revision,actor_id,current,created_at INTO rule_event FROM {namespace}.documents_standardproofretentionevent
            WHERE retention_id=rule.id ORDER BY revision DESC LIMIT 1;
        IF NOT FOUND OR rule_event.revision IS DISTINCT FROM rule.revision OR rule_event.actor_id IS DISTINCT FROM rule.updated_by_id
            OR rule_event.created_at IS DISTINCT FROM rule.updated_at
            OR pg_catalog.convert_to(rule_event.current::text,'UTF8')
                IS DISTINCT FROM pg_catalog.convert_to(({rule_snapshot})::text,'UTF8')
            OR rule.legal_hold OR rule.retention_until>pg_catalog.clock_timestamp() THEN
            RAISE EXCEPTION 'standard_cleanup_retention_invalid' USING ERRCODE='42501';
        END IF;
        rules := rules || pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('id',rule.id,'project_id',rule.project_id,
            'revision',rule.revision,'snapshot_sha256',{_sha_sql('rule_event.current')}));
    END LOOP;
    IF EXISTS(SELECT 1 FROM {namespace}.documents_standardgovernancerevision WHERE version_id=target.id)
        AND pg_catalog.jsonb_array_length(rules)<>pg_catalog.cardinality(projects) THEN
        RAISE EXCEPTION 'standard_cleanup_retention_missing' USING ERRCODE='42501';
    END IF;
{cleanup_receipt_selection_sql(namespace)}
    IF FOUND THEN
        IF receipt.version_id IS DISTINCT FROM target.id OR receipt.deletion_id IS DISTINCT FROM mra_deletion
            OR NOT COALESCE(({cleanup_original_receipt_approval_sql(namespace)}),false)
            OR receipt.result IS DISTINCT FROM 'retired' OR receipt.manifest_encoding IS DISTINCT FROM 'pg-jsonb-utf8-v1'
            OR receipt.manifest_sha256 IS DISTINCT FROM {_sha_sql('receipt.manifest')}
            OR receipt.manifest->'format_version' IS DISTINCT FROM '1'::jsonb
            OR receipt.manifest-ARRAY['format_version','revisions','adoptions','projections','notifications','retention_rules']
                IS DISTINCT FROM '{{}}'::jsonb
            OR pg_catalog.jsonb_typeof(receipt.manifest->'revisions') IS DISTINCT FROM 'array'
            OR pg_catalog.jsonb_typeof(receipt.manifest->'adoptions') IS DISTINCT FROM 'array'
            OR pg_catalog.jsonb_typeof(receipt.manifest->'projections') IS DISTINCT FROM 'array'
            OR pg_catalog.jsonb_typeof(receipt.manifest->'notifications') IS DISTINCT FROM 'array'
            OR pg_catalog.jsonb_typeof(receipt.manifest->'retention_rules') IS DISTINCT FROM 'array'
            OR (SELECT count(*) FROM {namespace}.documents_standardgovernancerevision WHERE version_id=target.id)
                <>pg_catalog.jsonb_array_length(receipt.manifest->'revisions')
            OR (SELECT count(*) FROM {namespace}.documents_projectstandardadoption a
                JOIN {namespace}.documents_standardgovernancerevision r ON r.id=a.standard_revision_id WHERE r.version_id=target.id)
                <>pg_catalog.jsonb_array_length(receipt.manifest->'adoptions')
            OR (SELECT count(*) FROM {namespace}.documents_standardproofprojection p
                LEFT JOIN {namespace}.documents_projectstandardadoption a ON a.id=p.adoption_id
                JOIN {namespace}.documents_standardgovernancerevision r ON r.id=COALESCE(p.standard_revision_id,a.standard_revision_id)
                WHERE r.version_id=target.id)<>pg_catalog.jsonb_array_length(receipt.manifest->'projections') THEN
            RAISE EXCEPTION 'standard_cleanup_receipt_changed' USING ERRCODE='42501';
        END IF;
{cleanup_continuation_inventory_sql(namespace)}
        FOR candidate IN SELECT key,value FROM pg_catalog.jsonb_each(receipt.manifest)
            WHERE key IN ('revisions','adoptions','projections','notifications','retention_rules') LOOP
            IF pg_catalog.jsonb_array_length(candidate.value)<>(SELECT count(DISTINCT item->'id')
                FROM pg_catalog.jsonb_array_elements(candidate.value) AS entries(item)) THEN
                RAISE EXCEPTION 'standard_cleanup_receipt_duplicate_asset' USING ERRCODE='42501';
            END IF;
        END LOOP;
        IF EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(receipt.manifest->'retention_rules') AS entries(item)
            WHERE pg_catalog.jsonb_typeof(item) IS DISTINCT FROM 'object'
                OR item-ARRAY['id','project_id','revision','snapshot_sha256'] IS DISTINCT FROM '{{}}'::jsonb
                OR COALESCE(item->>'snapshot_sha256','') !~ '^[0-9a-f]{{64}}$'
                OR NOT EXISTS(SELECT 1 FROM {namespace}.documents_standardproofretention t
                    JOIN {namespace}.documents_standardproofretentionevent e ON e.retention_id=t.id
                    WHERE t.version_id=target.id AND item->'id'=pg_catalog.to_jsonb(t.id)
                        AND item->'project_id'=pg_catalog.to_jsonb(t.project_id)
                        AND item->'revision'=pg_catalog.to_jsonb(e.revision)
                        AND item->>'snapshot_sha256'={_sha_sql('e.current')}))
            OR pg_catalog.jsonb_array_length(receipt.manifest->'retention_rules')<>pg_catalog.jsonb_array_length(rules) THEN
            RAISE EXCEPTION 'standard_cleanup_receipt_retention_changed' USING ERRCODE='42501';
        END IF;
        FOR fields IN SELECT item FROM pg_catalog.jsonb_array_elements(
            (receipt.manifest->'revisions') || (receipt.manifest->'adoptions')) AS entries(item) LOOP
            IF COALESCE(fields->>'reason_sha256','') !~ '^[0-9a-f]{{64}}$'
                OR COALESCE(fields->>'decision_reason_sha256','') !~ '^[0-9a-f]{{64}}$'
                OR COALESCE(fields->>'revocation_reason_sha256','') !~ '^[0-9a-f]{{64}}$' THEN
                RAISE EXCEPTION 'standard_cleanup_receipt_fingerprint_invalid' USING ERRCODE='42501';
            END IF;
        END LOOP;
        FOR asset IN SELECT {revision_columns} FROM {namespace}.documents_standardgovernancerevision WHERE version_id=target.id LOOP
            IF asset.retired_at IS DISTINCT FROM receipt.retired_at OR asset.source_snapshot IS DISTINCT FROM '{{}}'::jsonb
                OR asset.proposed_standard IS DISTINCT FROM '{{}}'::jsonb OR asset.approved_snapshot IS NOT NULL
                OR asset.reason IS DISTINCT FROM '' OR asset.decision_reason IS DISTINCT FROM '' OR asset.revocation_reason IS DISTINCT FROM ''
                OR NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(receipt.manifest->'revisions') AS entries(item)
                    WHERE pg_catalog.convert_to((item-ARRAY['reason_sha256','decision_reason_sha256','revocation_reason_sha256'])::text,'UTF8')
                        IS NOT DISTINCT FROM pg_catalog.convert_to(pg_catalog.jsonb_build_object('id',asset.id,
                            'record_revision',asset.record_revision,'source_metadata_sha256',asset.source_metadata_sha256,
                            'proposed_standard_sha256',asset.proposed_standard_sha256,
                            'approved_metadata_sha256',asset.approved_metadata_sha256,
                            'skeleton_sha256',{_skeleton_sha_sql('documents_standardgovernancerevision', 'asset')})::text,'UTF8')) THEN
                RAISE EXCEPTION 'standard_cleanup_retired_revision_changed' USING ERRCODE='42501';
            END IF;
        END LOOP;
        FOR asset IN SELECT {adoption_columns} FROM {namespace}.documents_projectstandardadoption a
            JOIN {namespace}.documents_standardgovernancerevision r ON r.id=a.standard_revision_id WHERE r.version_id=target.id LOOP
            IF asset.retired_at IS DISTINCT FROM receipt.retired_at OR asset.project_snapshot IS DISTINCT FROM '{{}}'::jsonb
                OR asset.reason IS DISTINCT FROM '' OR asset.decision_reason IS DISTINCT FROM '' OR asset.revocation_reason IS DISTINCT FROM ''
                OR NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(receipt.manifest->'adoptions') AS entries(item)
                    WHERE pg_catalog.convert_to((item-ARRAY['reason_sha256','decision_reason_sha256','revocation_reason_sha256'])::text,'UTF8')
                        IS NOT DISTINCT FROM pg_catalog.convert_to(pg_catalog.jsonb_build_object('id',asset.id,
                            'record_revision',asset.record_revision,'scope_sha256',asset.scope_sha256,
                            'skeleton_sha256',{_skeleton_sha_sql('documents_projectstandardadoption', 'asset')})::text,'UTF8')) THEN
                RAISE EXCEPTION 'standard_cleanup_retired_adoption_changed' USING ERRCODE='42501';
            END IF;
        END LOOP;
        FOR proof IN SELECT {projection_columns} FROM {namespace}.documents_standardproofprojection p
            LEFT JOIN {namespace}.documents_projectstandardadoption a ON a.id=p.adoption_id
            JOIN {namespace}.documents_standardgovernancerevision r ON r.id=COALESCE(p.standard_revision_id,a.standard_revision_id)
            WHERE r.version_id=target.id LOOP
            IF proof.retired_at IS DISTINCT FROM receipt.retired_at OR proof.canonical_text IS DISTINCT FROM ''
                OR proof.origin='retirement_reconstructed' AND NOT COALESCE(
                    ({cleanup_projection_approval_sql(namespace)}),false)
                OR NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(receipt.manifest->'projections') AS entries(item)
                    WHERE pg_catalog.convert_to(item::text,'UTF8') IS NOT DISTINCT FROM pg_catalog.convert_to(
                        pg_catalog.jsonb_build_object('id',proof.id,'sha256',proof.sha256,'kind',proof.kind,
                            'origin',proof.origin,'record_revision',proof.record_revision,
                            'standard_revision_id',proof.standard_revision_id,'adoption_id',proof.adoption_id,
                            'skeleton_sha256',{_skeleton_sha_sql('documents_standardproofprojection', 'proof')})::text,'UTF8')) THEN
                RAISE EXCEPTION 'standard_cleanup_retired_projection_changed' USING ERRCODE='42501';
            END IF;
        END LOOP;
        FOR notice IN SELECT n.id,n.version_id,n.event_type,n.event_key,n.payload
            FROM {namespace}.documents_documentevent n WHERE n.version_id=target.id LOOP
            SELECT count(*) INTO receipt_id FROM pg_catalog.jsonb_array_elements(
                receipt.manifest->'notifications') AS entries(item) WHERE item->'id'=pg_catalog.to_jsonb(notice.id);
            IF receipt_id=1 THEN
                IF notice.payload?'reason'
                    OR NOT COALESCE(({_notification_control_sql(namespace, maximum='receipt.deletion_revision', retired=True)}),false)
                    OR NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(receipt.manifest->'notifications') AS entries(item)
                WHERE item->'id' IS NOT DISTINCT FROM pg_catalog.to_jsonb(notice.id)
                    AND item-ARRAY['id','control_sha256','reason_sha256','had_reason','skeleton_sha256'] IS NOT DISTINCT FROM '{{}}'::jsonb
                    AND COALESCE(item->>'reason_sha256','') ~ '^[0-9a-f]{{64}}$'
                    AND pg_catalog.jsonb_typeof(item->'had_reason')='boolean'
                    AND item->>'control_sha256' IS NOT DISTINCT FROM {_sha_sql('notice.payload')}
                    AND item->>'skeleton_sha256'={_skeleton_sha_sql('documents_documentevent', 'notice')}) THEN
                    RAISE EXCEPTION 'standard_cleanup_retired_notification_changed' USING ERRCODE='42501';
                END IF;
            ELSIF receipt_id=0 THEN
                IF notice.event_type IS DISTINCT FROM 'document.version.delete_core'
                    OR notice.payload?'reason' OR NOT COALESCE(
                        ({_notification_control_sql(namespace, retirement='receipt')}),false) THEN
                    RAISE EXCEPTION 'standard_cleanup_continuation_notification_changed' USING ERRCODE='42501';
                END IF;
            ELSE
                RAISE EXCEPTION 'standard_cleanup_notification_partition_changed' USING ERRCODE='42501';
            END IF;
        END LOOP;
        IF authenticated_until<=pg_catalog.clock_timestamp() OR NOT EXISTS ({management})
            OR EXISTS(SELECT 1 FROM {namespace}.knowledge_bases_project p WHERE p.id=ANY(projects)
                AND p.id<>target.project_id AND NOT ({project_authorization})) THEN
            RAISE EXCEPTION 'standard_cleanup_authorization_expired' USING ERRCODE='42501';
        END IF;
        RETURN receipt.id;
    END IF;
    FOR proof IN SELECT {projection_columns},CASE WHEN p.adoption_id IS NULL THEN r.record_revision ELSE a.record_revision END AS source_revision,
        r.source_snapshot,r.source_metadata_sha256,
        r.proposed_standard,r.proposed_standard_sha256,r.approved_snapshot,r.approved_metadata_sha256,
        a.scope_sha256,a.project_snapshot,{adoption_scope} AS adoption_scope
        FROM {namespace}.documents_standardproofprojection p
        LEFT JOIN {namespace}.documents_projectstandardadoption a ON a.id=p.adoption_id
        JOIN {namespace}.documents_standardgovernancerevision r ON r.id=COALESCE(p.standard_revision_id,a.standard_revision_id)
        WHERE r.version_id=target.id ORDER BY p.id FOR UPDATE OF p LOOP
        CASE proof.kind
            WHEN 'cleanup_source_snapshot' THEN payload:=proof.source_snapshot; expected_digest:=proof.source_metadata_sha256;
            WHEN 'proposed_standard' THEN payload:=proof.proposed_standard; expected_digest:=proof.proposed_standard_sha256;
            WHEN 'cleanup_proposed_standard' THEN payload:=proof.proposed_standard; expected_digest:=proof.proposed_standard_sha256;
            WHEN 'approved_snapshot' THEN payload:=proof.approved_snapshot; expected_digest:=proof.approved_metadata_sha256;
            WHEN 'cleanup_approved_snapshot' THEN payload:=proof.approved_snapshot; expected_digest:=proof.approved_metadata_sha256;
            WHEN 'adoption_scope' THEN payload:=proof.adoption_scope; expected_digest:=proof.scope_sha256;
            WHEN 'cleanup_adoption_scope' THEN payload:=proof.adoption_scope; expected_digest:=proof.scope_sha256;
            WHEN 'project_snapshot' THEN payload:=proof.project_snapshot; expected_digest:=proof.sha256;
            ELSE RAISE EXCEPTION 'standard_cleanup_proof_kind_unknown' USING ERRCODE='42501';
        END CASE;
        IF proof.retired_at IS NOT NULL OR proof.encoding IS DISTINCT FROM 'python-json-utf8-v1' OR proof.schema_version<>1
            OR proof.origin='retirement_reconstructed' AND (proof.kind NOT IN ('cleanup_source_snapshot',
                'cleanup_proposed_standard','cleanup_approved_snapshot','cleanup_adoption_scope')
                OR NOT COALESCE(({cleanup_projection_approval_sql(namespace)}),false))
            OR proof.origin IN ('approval','reconstructed') AND (proof.deletion_id IS NOT NULL
                OR proof.deletion_revision IS NOT NULL OR proof.kind NOT IN ('proposed_standard',
                    'approved_snapshot','adoption_scope','project_snapshot'))
            OR proof.origin NOT IN ('approval','reconstructed','retirement_reconstructed')
            OR proof.sha256 IS DISTINCT FROM expected_digest OR proof.record_revision>proof.source_revision
            OR pg_catalog.octet_length(proof.canonical_text) NOT BETWEEN 1 AND 131072
            OR {_sha_sql('proof.canonical_text')} IS DISTINCT FROM proof.sha256
            OR pg_catalog.convert_to((proof.canonical_text::jsonb)::text,'UTF8')
                IS DISTINCT FROM pg_catalog.convert_to(payload::text,'UTF8') THEN
            RAISE EXCEPTION 'standard_cleanup_proof_changed' USING ERRCODE='42501';
        END IF;
        projections := projections || pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('id',proof.id,
            'sha256',proof.sha256,'kind',proof.kind,'origin',proof.origin,'record_revision',proof.record_revision,
            'standard_revision_id',proof.standard_revision_id,'adoption_id',proof.adoption_id,
            'skeleton_sha256',{_skeleton_sha_sql('documents_standardproofprojection', 'proof')}));
    END LOOP;
    FOR asset IN SELECT {revision_columns} FROM {namespace}.documents_standardgovernancerevision WHERE version_id=target.id ORDER BY id FOR UPDATE LOOP
        IF asset.retired_at IS NOT NULL OR NOT EXISTS(SELECT 1 FROM {namespace}.documents_standardproofprojection p
            WHERE p.standard_revision_id=asset.id AND p.record_revision=asset.record_revision AND p.deletion_id=mra_deletion
                AND p.deletion_revision=mra_revision AND p.origin='retirement_reconstructed' AND p.kind='cleanup_source_snapshot')
            OR NOT EXISTS(SELECT 1 FROM {namespace}.documents_standardproofprojection p WHERE p.standard_revision_id=asset.id
                AND p.record_revision=asset.record_revision AND p.deletion_id=mra_deletion AND p.deletion_revision=mra_revision
                AND p.origin='retirement_reconstructed' AND p.kind='cleanup_proposed_standard')
            OR asset.approved_snapshot IS NOT NULL AND NOT EXISTS(SELECT 1 FROM {namespace}.documents_standardproofprojection p
                WHERE p.standard_revision_id=asset.id AND p.record_revision=asset.record_revision AND p.deletion_id=mra_deletion
                AND p.deletion_revision=mra_revision AND p.origin='retirement_reconstructed' AND p.kind='cleanup_approved_snapshot') THEN
            RAISE EXCEPTION 'standard_cleanup_inputs_missing' USING ERRCODE='42501';
        END IF;
        fields := pg_catalog.jsonb_build_object('asset_kind','revision','asset_id',asset.id);
        revisions := revisions || pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('id',asset.id,
            'record_revision',asset.record_revision,'source_metadata_sha256',asset.source_metadata_sha256,
            'proposed_standard_sha256',asset.proposed_standard_sha256,'approved_metadata_sha256',asset.approved_metadata_sha256,
            'skeleton_sha256',{_skeleton_sha_sql('documents_standardgovernancerevision', 'asset')},
            'reason_sha256',{_sha_sql("fields || pg_catalog.jsonb_build_object('field','reason','value',asset.reason)")},
            'decision_reason_sha256',{_sha_sql("fields || pg_catalog.jsonb_build_object('field','decision_reason','value',asset.decision_reason)")},
            'revocation_reason_sha256',{_sha_sql("fields || pg_catalog.jsonb_build_object('field','revocation_reason','value',asset.revocation_reason)")}));
    END LOOP;
    FOR asset IN SELECT {adoption_columns} FROM {namespace}.documents_projectstandardadoption a
        JOIN {namespace}.documents_standardgovernancerevision r ON r.id=a.standard_revision_id
        WHERE r.version_id=target.id ORDER BY a.id FOR UPDATE OF a LOOP
        IF asset.retired_at IS NOT NULL OR NOT EXISTS(SELECT 1 FROM {namespace}.documents_standardproofprojection p
            WHERE p.adoption_id=asset.id AND p.record_revision=asset.record_revision AND p.deletion_id=mra_deletion
                AND p.deletion_revision=mra_revision AND p.origin='retirement_reconstructed' AND p.kind='cleanup_adoption_scope') THEN
            RAISE EXCEPTION 'standard_cleanup_inputs_missing' USING ERRCODE='42501';
        END IF;
        fields := pg_catalog.jsonb_build_object('asset_kind','adoption','asset_id',asset.id);
        adoptions := adoptions || pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('id',asset.id,
            'record_revision',asset.record_revision,'scope_sha256',asset.scope_sha256,
            'skeleton_sha256',{_skeleton_sha_sql('documents_projectstandardadoption', 'asset')},
            'reason_sha256',{_sha_sql("fields || pg_catalog.jsonb_build_object('field','reason','value',asset.reason)")},
            'decision_reason_sha256',{_sha_sql("fields || pg_catalog.jsonb_build_object('field','decision_reason','value',asset.decision_reason)")},
            'revocation_reason_sha256',{_sha_sql("fields || pg_catalog.jsonb_build_object('field','revocation_reason','value',asset.revocation_reason)")}));
    END LOOP;
    FOR notice IN SELECT n.id,n.version_id,n.event_type,n.event_key,n.payload FROM {namespace}.documents_documentevent n
        WHERE n.version_id=target.id ORDER BY n.id FOR UPDATE OF n LOOP
        IF NOT COALESCE(({_notification_control_sql(namespace)}),false) THEN
            RAISE EXCEPTION 'standard_cleanup_notification_unknown' USING ERRCODE='42501';
        END IF;
        fields := pg_catalog.jsonb_build_object('asset_kind','notification','asset_id',notice.id,'field','reason',
            'present',notice.payload?'reason','value',notice.payload->'reason');
        notifications := notifications || pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('id',notice.id,
            'control_sha256',{_sha_sql("notice.payload-'reason'")},'reason_sha256',{_sha_sql('fields')},
            'skeleton_sha256',{_skeleton_sha_sql('documents_documentevent', 'notice')},
            'had_reason',notice.payload?'reason'));
        IF notice.payload?'reason' THEN
            UPDATE {namespace}.documents_documentevent n SET payload=n.payload-'reason' WHERE n.id=notice.id;
        END IF;
    END LOOP;
    stamp := pg_catalog.clock_timestamp();
    UPDATE {namespace}.documents_standardproofprojection SET canonical_text='',retired_at=stamp WHERE id IN (
        SELECT p.id FROM {namespace}.documents_standardproofprojection p
        LEFT JOIN {namespace}.documents_projectstandardadoption a ON a.id=p.adoption_id
        JOIN {namespace}.documents_standardgovernancerevision r ON r.id=COALESCE(p.standard_revision_id,a.standard_revision_id)
        WHERE r.version_id=target.id);
    UPDATE {namespace}.documents_projectstandardadoption SET project_snapshot='{{}}',reason='',decision_reason='',
        revocation_reason='',retired_at=stamp WHERE standard_revision_id IN (
            SELECT id FROM {namespace}.documents_standardgovernancerevision WHERE version_id=target.id);
    UPDATE {namespace}.documents_standardgovernancerevision SET source_snapshot='{{}}',proposed_standard='{{}}',approved_snapshot=NULL,
        reason='',decision_reason='',revocation_reason='',retired_at=stamp WHERE version_id=target.id;
    IF authenticated_until<=pg_catalog.clock_timestamp() OR NOT EXISTS ({management})
        OR EXISTS(SELECT 1 FROM {namespace}.knowledge_bases_project p WHERE p.id=ANY(projects)
            AND p.id<>target.project_id AND NOT ({project_authorization})) THEN
        RAISE EXCEPTION 'standard_cleanup_authorization_expired' USING ERRCODE='42501';
    END IF;
    manifest := pg_catalog.jsonb_build_object('format_version',1,'revisions',revisions,'adoptions',adoptions,
        'projections',projections,'notifications',notifications,'retention_rules',rules);
    INSERT INTO {namespace}.documents_standardproofretirement(version_id,deletion_id,deletion_revision,actor_id,retired_at,
        result,manifest,manifest_sha256,manifest_encoding) VALUES(target.id,mra_deletion,mra_revision,mra_subject,stamp,
            'retired',manifest,{_sha_sql('manifest')},'pg-jsonb-utf8-v1') RETURNING id INTO receipt_id;
    RETURN receipt_id;
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_standard_proof_retire(mra_deletion bigint,mra_revision bigint) '
        'RETURNS bigint LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO pg_catalog, pg_temp '
        'SET TimeZone TO UTC AS $cleanup$\n' + body + '\n$cleanup$;')
    return {'body': body, 'definition': definition, 'sha256': hashlib.sha256(definition.encode()).hexdigest(),
            'installation_allowed': False, 'production_eligible': False}


def standard_cleanup_scope_function(*, cleanup_role, schema='public', using='default'):
    namespace = _identifier(schema)
    _identifier(cleanup_role)
    version = _context_int_sql('version_id')
    subject = _context_int_sql('subject_id')
    operation = _context_int_sql('deletion_id')
    revision = _context_int_sql('deletion_revision')
    management = _management_sql(schema=schema, using=using, policy=True)
    project_scope = _project_management_sql(namespace, 'mra_second', subject)
    body = f"""DECLARE deadline timestamptz; allowed boolean;
BEGIN
    BEGIN
        deadline := NULLIF(pg_catalog.current_setting('mra.standard_cleanup.authenticated_until',true),'')::timestamptz;
    EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN RETURN false;
    END;
    IF deadline IS NULL OR deadline<=pg_catalog.clock_timestamp()
        OR deadline>pg_catalog.clock_timestamp()+interval '65 seconds'
        OR pg_catalog.current_setting('mra.standard_cleanup.recovery_locked',true) IS DISTINCT FROM '0'
        OR NOT EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletion d WHERE d.id={operation}
            AND d.version_id={version} AND d.requested_revision={revision} AND d.requested_by_id={subject}
            AND d.identity_revision={_context_int_sql('identity_revision')}
            AND d.mfa_revision={_context_int_sql('mfa_revision')}
            AND d.status IN ('pending','blocked')) OR NOT EXISTS({management}) THEN
        RETURN false;
    END IF;
    CASE mra_kind
        WHEN 'revision' THEN allowed := mra_first={version} AND mra_second IS NULL AND mra_third IS NULL;
        WHEN 'adoption' THEN
            allowed := mra_third IS NULL AND EXISTS(SELECT 1 FROM {namespace}.documents_standardgovernancerevision r
                WHERE r.id=mra_first AND r.version_id={version})
                AND (current_user='{cleanup_role}' OR mra_second=(SELECT k.project_id FROM
                    {namespace}.documents_documentversion v JOIN {namespace}.documents_document doc ON doc.id=v.document_id
                    JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id WHERE v.id={version})
                    OR ({project_scope}));
        WHEN 'projection' THEN
            allowed := mra_third IS NULL AND ((mra_second IS NULL AND EXISTS(
                SELECT 1 FROM {namespace}.documents_standardgovernancerevision r
                WHERE r.id=mra_first AND r.version_id={version})) OR (mra_first IS NULL AND EXISTS(
                SELECT 1 FROM {namespace}.documents_projectstandardadoption a
                JOIN {namespace}.documents_standardgovernancerevision r ON r.id=a.standard_revision_id
                WHERE a.id=mra_second AND r.version_id={version})));
        WHEN 'approval_history' THEN allowed := mra_first={version} AND mra_second={operation}
            AND mra_third BETWEEN 1 AND {revision};
        WHEN 'retention' THEN allowed := mra_first={version} AND mra_third IS NULL
            AND (current_user='{cleanup_role}' OR mra_second=(SELECT k.project_id FROM
                {namespace}.documents_documentversion v JOIN {namespace}.documents_document doc ON doc.id=v.document_id
                JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id WHERE v.id={version})
                OR ({project_scope}));
        WHEN 'retention_event' THEN allowed := mra_second IS NULL AND mra_third IS NULL AND EXISTS(
            SELECT 1 FROM {namespace}.documents_standardproofretention t WHERE t.id=mra_first AND t.version_id={version});
        WHEN 'receipt_current' THEN allowed := mra_first={revision} AND mra_second={version} AND mra_third={operation}
            AND EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletionapproval a
                JOIN {namespace}.documents_documentdeletion d ON d.id=a.deletion_id
                WHERE d.id={operation} AND a.requested_revision={revision} AND a.continue_retirement_id IS NULL
                    AND {cleanup_current_approval_sql('d','a')});
        WHEN 'receipt_continue' THEN allowed := mra_second={version} AND mra_third={operation}
            AND EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletionapproval a
                JOIN {namespace}.documents_documentdeletion d ON d.id=a.deletion_id
                WHERE d.id={operation} AND a.requested_revision={revision} AND a.continue_retirement_id=mra_first
                    AND {cleanup_current_approval_sql('d','a')});
        WHEN 'receipt_inventory' THEN allowed := current_user='{cleanup_role}' AND mra_first={version}
            AND mra_second={operation} AND mra_third IS NULL;
        ELSE RETURN false;
    END CASE;
    RETURN COALESCE(allowed,false);
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_standard_cleanup_scope(mra_kind text,mra_first bigint,'
        'mra_second bigint,mra_third bigint) RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY INVOKER '
        'SET search_path TO pg_catalog, pg_temp AS $scope$\n' + body + '\n$scope$;')
    return {'body': body, 'definition': definition, 'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def standard_proof_cleanup_lock_function(*, schema='public', using='default'):
    # Keep the initial range/identity/retention lock block byte-identical to
    # retirement. This function returns no adoption payload or hidden IDs.
    source = standard_proof_cleanup_function(schema=schema, using=using)['body']
    marker = '    SELECT * INTO receipt FROM '
    if source.count(marker) != 1:
        raise DatabaseRoleError('standard_cleanup_lock_source_invalid')
    body = source[:source.index(marker)] + '    RETURN target.id;\nEND;'
    definition = (f'CREATE FUNCTION {_identifier(schema)}.mra_standard_proof_lock_scope(mra_deletion bigint,mra_revision bigint) '
        'RETURNS bigint LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO pg_catalog, pg_temp '
        'SET TimeZone TO UTC AS $locks$\n' + body + '\n$locks$;')
    return {'body': body, 'definition': definition, 'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def standard_cleanup_policies(*, runtime_role, cleanup_role, schema='public', using='default'):
    namespace = _identifier(schema)
    runtime, cleanup = _identifier(runtime_role), _identifier(cleanup_role)
    scopes = {
        'documents_standardgovernancerevision': "'revision'::text, version_id, NULL::bigint, NULL::bigint",
        'documents_projectstandardadoption': "'adoption'::text, standard_revision_id, project_id, NULL::bigint",
        'documents_standardproofprojection': "'projection'::text, standard_revision_id, adoption_id, NULL::bigint",
        'documents_standardproofretirement': "'receipt'::text, version_id, deletion_id, deletion_revision",
    }
    result = []
    for table, scope in scopes.items():
        for role_name, role in ((runtime_role, runtime), (cleanup_role, cleanup)):
            expression = f'{namespace}.mra_standard_cleanup_scope({scope})'
            commands = ['SELECT']
            if role_name == cleanup_role:
                commands.append('INSERT' if table == 'documents_standardproofretirement' else 'UPDATE')
            elif table == 'documents_standardproofprojection':
                commands.append('INSERT')
            elif table in STANDARD_CLEANUP_TABLES[:2]:
                commands.append('UPDATE')
            for command in commands:
                if table == 'documents_standardproofretirement':
                    expression = cleanup_receipt_policy_sql(namespace,
                        inventory=role_name == cleanup_role, insertion=command == 'INSERT')
                name = 'mra_standard_' + ('cleanup' if role_name == cleanup_role else 'runtime') + '_' + command.lower()
                clause = ('WITH CHECK' if command == 'INSERT' else 'USING') + f' ({expression})'
                if command == 'UPDATE':
                    clause += f' WITH CHECK ({expression})'
                result.append({'table': table, 'name': name, 'command': command, 'role': role_name,
                    'using': None if command == 'INSERT' else expression,
                    'check': expression if command in {'INSERT', 'UPDATE'} else None,
                    'sql': f'CREATE POLICY {_identifier(name)} ON {namespace}.{_identifier(table)} '
                           f'FOR {command} TO {role} {clause};'})
    return result


def standard_proof_cleanup_plan(*, runtime_role, cleanup_role, owner_role, database_name,
                                schema='public', using='default'):
    from .deletion_approval_artifacts import deletion_approval_artifact_contract
    runtime, cleanup, owner, namespace, database = map(_identifier,
        (runtime_role, cleanup_role, owner_role, schema, database_name))
    if len({runtime_role, cleanup_role, owner_role}) != 3:
        raise DatabaseRoleError('standard_cleanup_roles_must_be_separate')
    additions = deletion_approval_artifact_contract(runtime_role=runtime_role, cleanup_role=cleanup_role,
        owner_role=owner_role, schema=schema, using=using)
    protected = tuple(dict.fromkeys((*STANDARD_CLEANUP_TABLES, *additions['protected_tables'])))
    selects = {table: tuple(dict.fromkeys((*columns, *additions['select_columns'].get(table, ()))))
        for table, columns in standard_cleanup_select_columns().items()}
    for table, columns in additions['select_columns'].items():
        if table not in selects:
            selects[table] = columns
    updates = {table: tuple(dict.fromkeys((*columns, *additions['update_columns'].get(table, ()))))
        for table, columns in STANDARD_CLEANUP_UPDATE_COLUMNS.items()}
    updates.update({table: columns for table, columns in additions['update_columns'].items() if table not in updates})
    function = standard_proof_cleanup_function(schema=schema, using=using)
    lock_function = standard_proof_cleanup_lock_function(schema=schema, using=using)
    scope_function = standard_cleanup_scope_function(cleanup_role=cleanup_role, schema=schema, using=using)
    policies = [*standard_cleanup_policies(runtime_role=runtime_role, cleanup_role=cleanup_role, schema=schema, using=using),
                *additions['policies']]
    statements = ['BEGIN;', "SET LOCAL lock_timeout='5s';", "SET LOCAL statement_timeout='30s';",
        f"""DO $binding$ BEGIN
        IF current_database()<>'{database_name}' OR EXISTS(SELECT 1 FROM pg_catalog.pg_policy p
            JOIN pg_catalog.pg_class c ON c.oid=p.polrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='{schema}' AND c.relname IN ({','.join(repr(table) for table in protected)})) THEN
            RAISE EXCEPTION 'standard_cleanup_requires_empty_isolated_policy';
        END IF;
    END $binding$;""",
        f'CREATE ROLE {cleanup} NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;',
        f'REVOKE CREATE,TEMPORARY ON DATABASE {database} FROM {cleanup};',
        f'GRANT USAGE ON SCHEMA {namespace} TO {cleanup};']
    for table, columns in selects.items():
        statements.append(f'GRANT SELECT ({",".join(_identifier(name) for name in columns)}) '
                          f'ON {namespace}.{_identifier(table)} TO {cleanup};')
    for table, columns in updates.items():
        statements.append(f'GRANT UPDATE ({",".join(_identifier(name) for name in columns)}) '
                          f'ON {namespace}.{_identifier(table)} TO {cleanup};')
    statements.append(f'GRANT INSERT ({",".join(_identifier(name) for name in STANDARD_CLEANUP_RECEIPT_COLUMNS)}) '
                      f'ON {namespace}.documents_standardproofretirement TO {cleanup};')
    for table in protected:
        relation = f'{namespace}.{_identifier(table)}'
        statements.extend([f'ALTER TABLE {relation} ENABLE ROW LEVEL SECURITY;',
            f'ALTER TABLE {relation} FORCE ROW LEVEL SECURITY;',
            f'REVOKE UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER ON {relation} FROM PUBLIC,{runtime};'])
        statements.append(f"""DO $columns$ DECLARE names text; BEGIN
            SELECT pg_catalog.string_agg(pg_catalog.format('%I',attname),',' ORDER BY attnum) INTO names
                FROM pg_catalog.pg_attribute WHERE attrelid='{relation}'::regclass AND attnum>0 AND NOT attisdropped;
            EXECUTE pg_catalog.format('REVOKE UPDATE (%s),REFERENCES (%s) ON {relation} FROM PUBLIC,{runtime}',names,names);
            IF '{table}'='documents_standardproofretirement' THEN
                EXECUTE pg_catalog.format('REVOKE INSERT (%s),SELECT (%s) ON {relation} FROM PUBLIC,{runtime}',names,names);
            END IF;
        END $columns$;""")
        if table in STANDARD_CLEANUP_TABLES[:2]:
            statements.append(f'GRANT UPDATE (id) ON {relation} TO {runtime};')
    # New approval history is append-only. Each grant is limited to the exact
    # columns/context inspected by this same installation contract.
    for table in additions['protected_tables']:
        relation = f'{namespace}.{_identifier(table)}'
        statements.extend([f'REVOKE ALL ON {relation} FROM PUBLIC,{runtime},{cleanup};',
            f"""DO $approval_columns$ DECLARE names text; BEGIN
                SELECT pg_catalog.string_agg(pg_catalog.format('%I',attname),',' ORDER BY attnum) INTO names
                    FROM pg_catalog.pg_attribute WHERE attrelid='{relation}'::regclass AND attnum>0 AND NOT attisdropped;
                EXECUTE pg_catalog.format('REVOKE SELECT (%s),INSERT (%s),UPDATE (%s),REFERENCES (%s) ON {relation} '
                    'FROM PUBLIC,{runtime},{cleanup}',names,names,names,names);
            END $approval_columns$;""",
            f'GRANT SELECT ({",".join(_identifier(name) for name in selects[table])}) ON {relation} TO {cleanup};'])
        if table in updates:
            statements.append(f'GRANT UPDATE ({",".join(_identifier(name) for name in updates[table])}) '
                f'ON {relation} TO {cleanup};')
    for table, columns in additions['runtime_select_columns'].items():
        statements.append(f'GRANT SELECT ({",".join(_identifier(name) for name in columns)}) '
            f'ON {namespace}.{_identifier(table)} TO {runtime};')
    for table, columns in additions['runtime_insert_columns'].items():
        statements.append(f'GRANT INSERT ({",".join(_identifier(name) for name in columns)}) '
            f'ON {namespace}.{_identifier(table)} TO {runtime};')
    for table, columns in additions['runtime_update_columns'].items():
        statements.append(f'GRANT UPDATE ({",".join(_identifier(name) for name in columns)}) '
            f'ON {namespace}.{_identifier(table)} TO {runtime};')
    for table in additions['runtime_sequences']:
        statements.append(f"""DO $approval_sequence$ DECLARE seq regclass; BEGIN
            seq:=pg_catalog.pg_get_serial_sequence('{namespace}.{_identifier(table)}','id')::regclass;
            IF seq IS NULL THEN RAISE EXCEPTION 'deletion_approval_sequence_missing'; END IF;
            EXECUTE pg_catalog.format('REVOKE ALL ON SEQUENCE %s FROM PUBLIC,%I,%I',
                seq,'{cleanup_role}','{runtime_role}');
            EXECUTE pg_catalog.format('GRANT USAGE ON SEQUENCE %s TO %I',seq,'{runtime_role}');
        END $approval_sequence$;""")
    statements.extend([
        f'REVOKE INSERT,SELECT ON {namespace}.documents_standardproofretirement FROM PUBLIC,{runtime};',
        f'GRANT SELECT (id,deletion_id,deletion_revision,version_id,actor_id,retired_at,result) '
        f'ON {namespace}.documents_standardproofretirement TO {runtime};',
        scope_function['definition'],
        f'ALTER FUNCTION {namespace}.mra_standard_cleanup_scope(text,bigint,bigint,bigint) OWNER TO {owner};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_standard_cleanup_scope(text,bigint,bigint,bigint) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_standard_cleanup_scope(text,bigint,bigint,bigint) TO {runtime},{cleanup};',
        *additions['before_policy_sql'],
        *[item['sql'] for item in policies],
        f"""DO $sequence$ DECLARE seq regclass; BEGIN
            seq:=pg_catalog.pg_get_serial_sequence('{namespace}.documents_standardproofretirement','id')::regclass;
            IF seq IS NULL THEN RAISE EXCEPTION 'standard_cleanup_receipt_sequence_missing'; END IF;
            EXECUTE pg_catalog.format('GRANT USAGE ON SEQUENCE %s TO %I',seq,'{cleanup_role}');
        END $sequence$;""",
        lock_function['definition'],
        f'ALTER FUNCTION {namespace}.mra_standard_proof_lock_scope(bigint,bigint) OWNER TO {cleanup};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_standard_proof_lock_scope(bigint,bigint) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_standard_proof_lock_scope(bigint,bigint) TO {runtime};',
        function['definition'], f'ALTER FUNCTION {namespace}.mra_standard_proof_retire(bigint,bigint) OWNER TO {cleanup};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_standard_proof_retire(bigint,bigint) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_standard_proof_retire(bigint,bigint) TO {runtime};',
        *additions['after_policy_sql'], 'COMMIT;',
    ])
    text = '\n'.join(statements)
    return {'sql': text, 'sha256': hashlib.sha256(text.encode()).hexdigest(), 'runtime_role': runtime_role,
            'cleanup_role': cleanup_role, 'owner_role': owner_role, 'database_name': database_name,
            'schema': schema, 'policies': policies, 'function_sha256': function['sha256'],
            'scope_function_sha256': scope_function['sha256'],
            'lock_function_sha256': lock_function['sha256'],
            'installation_allowed': False, 'production_eligible': False}
