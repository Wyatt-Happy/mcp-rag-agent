"""Fixed additions to the single isolated cleanup/approval installation plan."""
import hashlib
from importlib import import_module
from types import SimpleNamespace

from operations.database_roles import DatabaseRoleError, _identifier
from documents.deletion_approval_policy import (
    deletion_approval_lock_function, deletion_approval_management_sql,
)
from documents.standard_cleanup_policy import _project_management_sql


DELETION_APPROVAL_HISTORY_TABLE = 'documents_documentdeletionapproval'
DELETION_APPROVAL_HISTORY_COLUMNS = (
    'id', 'deletion_id', 'version_id', 'requested_revision', 'actor_id', 'identity_revision',
    'mfa_revision', 'policy_version', 'source_key', 'source_sha256', 'source_size',
    'requested_at', 'registered_at', 'origin', 'previous_revision', 'continue_retirement_id',
    'reason_encoding', 'reason_sha256',
)
DELETION_APPROVAL_RLS_TABLES = (
    'documents_standardgovernancerevision', 'documents_projectstandardadoption',
    'documents_standardproofretention', 'documents_standardproofretentionevent',
    DELETION_APPROVAL_HISTORY_TABLE, 'documents_standardproofretirement',
)


def deletion_approval_context_int_sql(name, *, prefix='mra.deletion_approval'):
    raw = f"pg_catalog.current_setting('{prefix}.{name}',true)"
    return (f"(CASE WHEN COALESCE({raw},'') ~ '^[1-9][0-9]{{0,18}}$' THEN CASE WHEN "
            f"{raw}::numeric<=9223372036854775807 THEN {raw}::bigint ELSE NULL END ELSE NULL END)")


def deletion_approval_scope_function(*, cleanup_role, schema='public', using='default'):
    namespace = _identifier(schema)
    _identifier(cleanup_role)
    version = deletion_approval_context_int_sql('version_id')
    subject = deletion_approval_context_int_sql('subject_id')
    revision = deletion_approval_context_int_sql('requested_revision')
    management = deletion_approval_management_sql(schema=schema, using=using, policy=True)
    # Policy expressions must fail closed on malformed settings without casting
    # an unchecked bigint supplied through a pooled connection.
    for field in ('subject_id', 'identity_revision', 'mfa_revision', 'version_id'):
        management = management.replace(
            f"NULLIF(pg_catalog.current_setting('mra.deletion_approval.{field}',true),'')::bigint",
            deletion_approval_context_int_sql(field))
    project_scope = _project_management_sql(namespace, 'mra_second', subject)
    retention_scope = _project_management_sql(namespace, 'rule.project_id', subject)
    current_request = (f'EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletion d '
        f'WHERE d.id=mra_second AND d.version_id={version})')
    project_allowed = (f"(current_user='{cleanup_role}' OR EXISTS(SELECT 1 FROM "
        f'{namespace}.documents_documentversion v JOIN {namespace}.documents_document doc ON doc.id=v.document_id '
        f'JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id '
        f'WHERE v.id={version} AND k.project_id=mra_second) OR ({project_scope}))')
    project_bound = (f'EXISTS(SELECT 1 FROM {namespace}.documents_documentversion v '
        f'JOIN {namespace}.documents_document doc ON doc.id=v.document_id '
        f'JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id '
        f'WHERE v.id={version} AND k.project_id=mra_second) OR EXISTS(SELECT 1 FROM '
        f'{namespace}.documents_projectstandardadoption a JOIN {namespace}.documents_standardgovernancerevision r '
        f'ON r.id=a.standard_revision_id WHERE r.version_id={version} AND a.project_id=mra_second)')
    body = f"""DECLARE deadline timestamptz; allowed boolean;
BEGIN
    IF mra_kind='approval_commit' THEN
        RETURN COALESCE(current_user='{cleanup_role}' AND mra_first IS NULL
            AND mra_second={deletion_approval_context_int_sql('deletion_id', prefix='mra.deletion_commit')}
            AND mra_third IS NULL,false);
    END IF;
    BEGIN
        deadline:=NULLIF(pg_catalog.current_setting('mra.deletion_approval.authenticated_until',true),'')::timestamptz;
    EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN RETURN false;
    END;
    IF deadline IS NULL OR deadline<=pg_catalog.clock_timestamp()
        OR deadline>pg_catalog.clock_timestamp()+interval '65 seconds'
        OR pg_catalog.current_setting('mra.deletion_approval.recovery_locked',true) IS DISTINCT FROM '0'
        OR NULLIF(pg_catalog.current_setting('mra.standard_cleanup.subject_id',true),'') IS NOT NULL
        OR {version} IS NULL OR {subject} IS NULL OR {revision} IS NULL
        OR {revision}>=9223372036854775807
        OR NOT EXISTS(SELECT 1 FROM {namespace}.documents_documentversion v WHERE v.id={version}
            AND (v.governance_revision={revision} OR v.governance_revision>{revision} AND EXISTS(
                SELECT 1 FROM {namespace}.documents_documentdeletion d WHERE d.version_id=v.id
                AND d.requested_revision={revision} AND d.status IN ('pending','blocked','core_purged'))))
        OR NOT EXISTS({management}) THEN
        RETURN false;
    END IF;
    CASE mra_kind
        WHEN 'revision' THEN allowed:=mra_first={version} AND mra_second IS NULL AND mra_third IS NULL;
        WHEN 'adoption' THEN allowed:=mra_third IS NULL AND EXISTS(
            SELECT 1 FROM {namespace}.documents_standardgovernancerevision r
            WHERE r.id=mra_first AND r.version_id={version}) AND {project_allowed};
        WHEN 'retention' THEN allowed:=mra_first={version} AND mra_third IS NULL
            AND ({project_bound}) AND {project_allowed};
        WHEN 'retention_event' THEN allowed:=mra_second IS NULL AND mra_third IS NULL AND EXISTS(
            SELECT 1 FROM {namespace}.documents_standardproofretention rule
            WHERE rule.id=mra_first AND rule.version_id={version}
                AND (current_user='{cleanup_role}' OR rule.project_id=(SELECT k.project_id FROM
                    {namespace}.documents_documentversion v JOIN {namespace}.documents_document doc ON doc.id=v.document_id
                    JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id WHERE v.id={version})
                    OR ({retention_scope})));
        WHEN 'approval_history' THEN allowed:=mra_first={version} AND {current_request}
            AND mra_third BETWEEN 1 AND {revision};
        WHEN 'approval_current' THEN allowed:=mra_first={version} AND mra_third={revision}
            AND EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletion d WHERE d.id=mra_second
                AND d.version_id={version} AND d.requested_revision={revision} AND d.requested_by_id={subject}
                AND d.identity_revision={deletion_approval_context_int_sql('identity_revision')}
                AND d.mfa_revision={deletion_approval_context_int_sql('mfa_revision')} AND d.status='pending');
        WHEN 'receipt' THEN allowed:=mra_first={version} AND {current_request}
            AND mra_third BETWEEN 1 AND {revision};
        ELSE RETURN false;
    END CASE;
    RETURN COALESCE(allowed,false);
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_deletion_approval_scope(mra_kind text,mra_first bigint,'
        'mra_second bigint,mra_third bigint) RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY INVOKER '
        'SET search_path TO pg_catalog, pg_temp AS $approval_scope$\n' + body + '\n$approval_scope$;')
    return {'body': body, 'definition': definition, 'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def deletion_approval_policies(*, runtime_role, cleanup_role, schema='public'):
    namespace = _identifier(schema)
    scopes = {
        'documents_standardgovernancerevision': "'revision'::text, version_id, NULL::bigint, NULL::bigint",
        'documents_projectstandardadoption': "'adoption'::text, standard_revision_id, project_id, NULL::bigint",
        'documents_standardproofretention': "'retention'::text, version_id, project_id, NULL::bigint",
        'documents_standardproofretentionevent': "'retention_event'::text, retention_id, NULL::bigint, NULL::bigint",
        DELETION_APPROVAL_HISTORY_TABLE: "'approval_history'::text, version_id, deletion_id, requested_revision",
        'documents_standardproofretirement': "'receipt'::text, version_id, deletion_id, deletion_revision",
    }
    policies = []

    def append(table, name, role, command, expression):
        clause = ('WITH CHECK' if command == 'INSERT' else 'USING') + f' ({expression})'
        if command == 'UPDATE':
            clause += f' WITH CHECK ({expression})'
        policies.append({'table': table, 'name': name, 'role': role, 'command': command,
            'using': None if command == 'INSERT' else expression,
            'check': expression if command in {'UPDATE', 'INSERT'} else None,
            'sql': f'CREATE POLICY {_identifier(name)} ON {namespace}.{_identifier(table)} '
                   f'FOR {command} TO {_identifier(role)} {clause};'})

    for table, scope in scopes.items():
        for label, role in (('runtime', runtime_role), ('cleanup', cleanup_role)):
            expression = f'{namespace}.mra_deletion_approval_scope({scope})'
            append(table, 'mra_approval_' + label + '_select', role, 'SELECT', expression)
            if table == 'documents_standardproofretention':
                append(table, 'mra_approval_' + label + '_lock', role, 'UPDATE', expression)
    for table in ('documents_standardproofretention', 'documents_standardproofretentionevent',
                  DELETION_APPROVAL_HISTORY_TABLE):
        for label, role in (('runtime', runtime_role), ('cleanup', cleanup_role)):
            expression = f'{namespace}.mra_standard_cleanup_scope({scopes[table]})'
            append(table, 'mra_approval_history_' + label + '_select', role, 'SELECT', expression)
            if table == 'documents_standardproofretention':
                append(table, 'mra_approval_history_' + label + '_lock', role, 'UPDATE', expression)
    expression = f"{namespace}.mra_deletion_approval_scope('approval_current'::text, version_id, deletion_id, requested_revision)"
    append(DELETION_APPROVAL_HISTORY_TABLE, 'mra_approval_runtime_insert', runtime_role, 'INSERT', expression)
    expression = f"{namespace}.mra_deletion_approval_scope('approval_commit'::text, NULL::bigint, deletion_id, NULL::bigint)"
    append(DELETION_APPROVAL_HISTORY_TABLE, 'mra_approval_commit_select', cleanup_role, 'SELECT', expression)
    return policies


def deletion_approval_guard_specs():
    statements = []
    collector = SimpleNamespace(connection=SimpleNamespace(vendor='postgresql'),
        execute=lambda statement, params=None: statements.append(statement))
    import_module('documents.migrations.0019_deletion_approval_history').install_approval_guards(None, collector)
    functions = {}
    for name, delimiter, owner, definer in (
        ('mra_deletion_approval_guard', '$approval$', 'owner', False),
        ('mra_deletion_approval_consistency', '$consistent$', 'cleanup', True),
        ('mra_deletion_approval_truncate_guard', '$truncate$', 'owner', False),
    ):
        matches = [statement for statement in statements if statement.startswith('CREATE FUNCTION ' + name + '()')]
        if len(matches) != 1 or len(matches[0].split(delimiter)) != 3:
            raise DatabaseRoleError('deletion_approval_guard_source_invalid')
        functions[name] = {'body': matches[0].split(delimiter)[1], 'owner_kind': owner, 'definer': definer,
            'return_type': 2279, 'argtypes': '', 'argnames': None, 'configs': ['search_path=pg_catalog, pg_temp'],
            'executor_kinds': (owner,)}
    triggers = []
    for table in ('documents_documentdeletion', DELETION_APPROVAL_HISTORY_TABLE, 'documents_documentevent'):
        triggers.append({'table': table, 'name': 'mra_deletion_approval_guard', 'type': 31,
                         'constraint': False, 'deferrable': False, 'deferred': False})
        triggers.append({'table': table, 'name': 'mra_deletion_approval_truncate_guard', 'type': 34,
                         'constraint': False, 'deferrable': False, 'deferred': False})
        if table != 'documents_documentevent':
            triggers.append({'table': table, 'name': 'mra_deletion_approval_consistency', 'type': 21,
                             'constraint': True, 'deferrable': True, 'deferred': True})
    return {'functions': functions, 'triggers': triggers}


def deletion_approval_artifact_contract(*, runtime_role, cleanup_role, owner_role, schema='public', using='default'):
    for value in (runtime_role, cleanup_role, owner_role, schema):
        _identifier(value)
    if len({runtime_role, cleanup_role, owner_role}) != 3:
        raise DatabaseRoleError('deletion_approval_roles_must_be_separate')
    namespace, runtime, cleanup, owner = map(_identifier, (schema, runtime_role, cleanup_role, owner_role))
    scope = deletion_approval_scope_function(cleanup_role=cleanup_role, schema=schema, using=using)
    lock = deletion_approval_lock_function(schema=schema, using=using)
    functions = {
        'mra_deletion_approval_scope': {**scope, 'owner_kind': 'owner', 'definer': False,
            'return_type': 16, 'argtypes': '25 20 20 20',
            'argnames': ['mra_kind', 'mra_first', 'mra_second', 'mra_third'],
            'configs': ['search_path=pg_catalog, pg_temp'], 'executor_kinds': ('owner', 'runtime', 'cleanup')},
        'mra_deletion_approval_lock_scope': {**lock, 'owner_kind': 'cleanup', 'definer': True,
            'return_type': 20, 'argtypes': '20 20', 'argnames': ['mra_version', 'mra_revision'],
            'configs': ['search_path=pg_catalog, pg_temp', 'TimeZone=utc'], 'executor_kinds': ('cleanup', 'runtime')},
    }
    guards = deletion_approval_guard_specs()
    policies = deletion_approval_policies(runtime_role=runtime_role, cleanup_role=cleanup_role, schema=schema)
    before = [scope['definition'],
        f'ALTER FUNCTION {namespace}.mra_deletion_approval_scope(text,bigint,bigint,bigint) OWNER TO {owner};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_deletion_approval_scope(text,bigint,bigint,bigint) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_deletion_approval_scope(text,bigint,bigint,bigint) TO {runtime},{cleanup};']
    after = [lock['definition'],
        f'ALTER FUNCTION {namespace}.mra_deletion_approval_lock_scope(bigint,bigint) OWNER TO {cleanup};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_deletion_approval_lock_scope(bigint,bigint) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_deletion_approval_lock_scope(bigint,bigint) TO {runtime};',
        f'ALTER FUNCTION {namespace}.mra_deletion_approval_consistency() OWNER TO {cleanup};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_deletion_approval_consistency() FROM PUBLIC,{runtime},{owner};']
    return {
        'role_names': {'runtime': runtime_role, 'cleanup': cleanup_role, 'owner': owner_role},
        'select_columns': {DELETION_APPROVAL_HISTORY_TABLE: DELETION_APPROVAL_HISTORY_COLUMNS,
            'documents_documentversion': ('governance_revision',),
            'documents_documentdeletion': ('mfa_revision', 'reason', 'requested_at'),
            'documents_standardproofretentionevent': ('reason',)},
        'update_columns': {}, 'insert_columns': {},
        'runtime_select_columns': {
            DELETION_APPROVAL_HISTORY_TABLE: DELETION_APPROVAL_HISTORY_COLUMNS,
            'documents_standardproofretention': ('id', 'version_id', 'project_id', 'revision', 'legal_hold',
                'retention_until', 'updated_by_id', 'updated_at'),
            'documents_standardproofretentionevent': ('id', 'retention_id', 'revision', 'actor_id', 'reason', 'current', 'created_at'),
        },
        'runtime_insert_columns': {DELETION_APPROVAL_HISTORY_TABLE: DELETION_APPROVAL_HISTORY_COLUMNS[1:]},
        'runtime_update_columns': {'documents_standardproofretention': ('id',)},
        'runtime_sequences': (DELETION_APPROVAL_HISTORY_TABLE,), 'cleanup_sequences': (),
        'protected_tables': (DELETION_APPROVAL_HISTORY_TABLE, 'documents_standardproofretention', 'documents_standardproofretentionevent'),
        'functions': functions, 'guard_specs': guards, 'policies': policies,
        'before_policy_sql': before, 'after_policy_sql': after,
        'installation_allowed': False, 'production_eligible': False,
    }


def deletion_approval_plan(*, runtime_role, cleanup_role, owner_role, database_name, schema='public', using='default'):
    # One plan owns all functions, policies, grants and exact expectations.
    # A second plan must never layer mutually exclusive cleanup checks.
    from documents.standard_cleanup_policy import standard_proof_cleanup_plan
    return standard_proof_cleanup_plan(runtime_role=runtime_role, cleanup_role=cleanup_role,
        owner_role=owner_role, database_name=database_name, schema=schema, using=using)
