"""Compile read predicates from the same lazy authorization ORM as the UI.

This module only produces source for review. It never installs SQL or enables
RLS on a live database. Installation and exact-definition validation are a
separate boundary; no generated source alone constitutes RLS enforcement.
"""
import hashlib
import re

from django.db import connections
from django.db.models import BigIntegerField
from django.db.models.expressions import RawSQL
from psycopg import sql

from knowledge_bases.authorization_query import authorized_libraries
from operations.database_roles import DatabaseRoleError, _identifier
from .models import Document
from .read_policy import visible_versions, workflow_versions


READ_POLICY_TABLES = ('documents_document', 'documents_documentversion', 'ingestion_contentchunk')

READ_POLICY_COLUMNS = {
    'auth_user': ('id', 'is_active'),
    'identity_identitystate': ('id', 'user_id', 'revision'),
    'identity_managedlocalidentity': ('id', 'user_id', 'responsible_id', 'revision', 'active', 'expires_at', 'review_due_at'),
    'identity_breakglassaccount': ('id', 'subject_id'),
    'identity_breakglassevent': ('id', 'account_id', 'action', 'details'),
    'knowledge_bases_knowledgebase': ('id', 'project_id', 'security_level', 'published',
                                    'access_scope', 'recovery_authorization_pending', 'recovery_content_pending'),
    'knowledge_bases_project': ('id', 'organization_id'),
    'knowledge_bases_accessgrant': ('id', 'user_id', 'knowledge_base_id', 'role', 'clearance', 'denied', 'expires_at', 'scoped_actions'),
    'knowledge_bases_actiongrant': ('id', 'user_id', 'knowledge_base_id', 'action', 'clearance', 'expires_at'),
    'knowledge_bases_projectmembership': ('id', 'user_id', 'project_id', 'role', 'clearance', 'denied', 'expires_at', 'scoped_actions'),
    'knowledge_bases_projectactiongrant': ('id', 'user_id', 'project_id', 'action', 'clearance', 'expires_at'),
    'knowledge_bases_organizationmembership': ('id', 'user_id', 'organization_id', 'role', 'clearance', 'denied', 'expires_at'),
    'documents_document': ('id', 'knowledge_base_id', 'created_by_id'),
    'documents_documentversion': ('id', 'document_id', 'status'),
    'documents_documentdeletion': ('id', 'version_id'),
    'ingestion_contentchunk': ('id', 'version_id', 'is_current'),
}


def _compiled_query(queryset, *, schema, using, dependencies):
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DatabaseRoleError('document_rls_requires_postgresql')
    query = queryset.order_by().query
    statement, parameters = query.get_compiler(using=using).as_sql()
    # The compiler supplies bind slots, not SQL text from a client. Literal
    # rendering belongs to psycopg; never interpolate Python repr/JSON.
    parts = statement.split('%s')
    if len(parts) != len(parameters) + 1:
        raise DatabaseRoleError('document_rls_query_shape_invalid')
    statement = parts[0] + ''.join(sql.Literal(value).as_string() + part
                                  for value, part in zip(parameters, parts[1:]))
    # Django's SQL compiler quotes concrete tables but does not schema-qualify
    # them. Qualify actual model table names, including nested subqueries.
    from django.apps import apps
    tables = {model._meta.db_table for model in apps.get_models(include_auto_created=True)}
    namespace = _identifier(schema)
    for table in sorted(tables, key=len, reverse=True):
        quoted = _identifier(table)
        pattern = r'\b(FROM|JOIN)\s+' + re.escape(quoted) + r'(?=\s|\))'
        statement, count = re.subn(pattern, lambda match: match.group(1) + ' ' + namespace + '.' + quoted,
                                   statement)
        if count:
            dependencies.add(table)
    return statement


def document_read_function(*, schema='public', using='default'):
    """Return exact source plus its dependency inventory; no SQL execution."""
    namespace = _identifier(schema)
    dependencies = set()
    user_id = RawSQL('mra_subject', (), output_field=BigIntegerField())
    revision = RawSQL('mra_identity_revision', (), output_field=BigIntegerField())
    mfa_revision = RawSQL('mra_factor_revision', (), output_field=BigIntegerField())
    resource_id = RawSQL('mra_resource', (), output_field=BigIntegerField())

    def libraries(action):
        return authorized_libraries(user_id, action, identity_revision=revision,
                                    mfa_revision=mfa_revision, require_managed=True)

    def compile_rows(queryset):
        return _compiled_query(queryset.values('pk'), schema=schema, using=using, dependencies=dependencies)

    branches = []
    for action in ('read', 'browse', 'download', 'export'):
        versions = visible_versions(user_id, libraries, action)
        version_sql = compile_rows(versions.filter(pk=resource_id))
        document_sql = compile_rows(Document.objects.filter(
            pk=resource_id, documentversion__in=versions.values('pk')))
        # A browse user may inspect older/unpublished chunks only when the
        # same source version is visible through an actual workflow action.
        from ingestion.models import ContentChunk
        chunks = ContentChunk.objects.filter(pk=resource_id, version_id__in=versions.values('pk'))
        if action == 'browse':
            from django.db.models import Q
            chunks = chunks.filter(Q(is_current=True) | Q(
                version_id__in=workflow_versions(user_id, libraries).values('pk')))
        else:
            chunks = chunks.filter(is_current=True)
        chunk_sql = compile_rows(chunks)
        branches.append(f"""WHEN '{action}' THEN
            CASE mra_kind
                WHEN 'document' THEN RETURN EXISTS ({document_sql});
                WHEN 'version' THEN RETURN EXISTS ({version_sql});
                WHEN 'chunk' THEN RETURN EXISTS ({chunk_sql});
                ELSE RETURN false;
            END CASE;""")
    body = """DECLARE
    mra_subject bigint;
    mra_identity_revision bigint;
    mra_factor_revision bigint;
    mra_action text;
    raw_subject text := pg_catalog.current_setting('mra.user_id', true);
    raw_identity text := pg_catalog.current_setting('mra.identity_revision', true);
    raw_factor text := pg_catalog.current_setting('mra.mfa_revision', true);
BEGIN
    IF mra_resource IS NULL OR mra_resource < 1 OR mra_kind IS NULL
        OR pg_catalog.current_setting('mra.recovery_locked', true) IS DISTINCT FROM '0'
        OR raw_subject IS NULL OR raw_identity IS NULL OR raw_factor IS NULL
        OR raw_subject !~ '^[1-9][0-9]{0,17}$'
        OR raw_identity !~ '^[1-9][0-9]{0,17}$'
        OR raw_factor !~ '^[1-9][0-9]{0,17}$' THEN
        RETURN false;
    END IF;
    mra_subject := raw_subject::bigint;
    mra_identity_revision := raw_identity::bigint;
    mra_factor_revision := raw_factor::bigint;
    mra_action := pg_catalog.current_setting('mra.document_action', true);
    CASE mra_action
""" + '\n'.join(branches) + """
        ELSE RETURN false;
    END CASE;
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_document_read(mra_kind text, mra_resource bigint) '
                  'RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER '
                  'SET search_path TO pg_catalog, pg_temp AS $mra_read$\n'
                  + body + '\n$mra_read$;')
    if dependencies - READ_POLICY_COLUMNS.keys():
        raise DatabaseRoleError('document_rls_dependency_unreviewed')
    return {'format_version': 1, 'definition': definition, 'body': body,
            'sha256': hashlib.sha256(definition.encode('utf-8')).hexdigest(),
            'dependencies': sorted(dependencies), 'protected_tables': list(READ_POLICY_TABLES),
            'installed': False, 'production_eligible': False}


def document_rls_plan(*, runtime_role, predicate_role, owner_role, database_name,
                      schema='public', using='default'):
    """First installation only, exclusively in a separate read-only pilot DB."""
    runtime, predicate, owner, database, namespace = map(
        _identifier, (runtime_role, predicate_role, owner_role, database_name, schema))
    if len({runtime_role, predicate_role, owner_role}) != 3:
        raise DatabaseRoleError('document_rls_roles_must_be_separate')
    function = document_read_function(schema=schema, using=using)
    statements = [
        '-- READ-ONLY ISOLATED PILOT. Review first; this generator never executes SQL.',
        'BEGIN;', "SET LOCAL lock_timeout='5s';", "SET LOCAL statement_timeout='30s';",
        f"""DO $mra$
DECLARE runtime_oid oid; predicate_oid oid; owner_oid oid;
BEGIN
    SELECT oid INTO runtime_oid FROM pg_roles WHERE rolname='{runtime_role}';
    SELECT oid INTO predicate_oid FROM pg_roles WHERE rolname='{predicate_role}';
    SELECT oid INTO owner_oid FROM pg_roles WHERE rolname='{owner_role}';
    IF current_database()<>'{database_name}'
        OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=current_user AND rolsuper)
        OR runtime_oid IS NULL OR predicate_oid IS NULL OR owner_oid IS NULL THEN
        RAISE EXCEPTION 'document_rls_role_binding_invalid';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE oid IN (runtime_oid,predicate_oid)
        AND (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication OR rolinherit))
        OR EXISTS (SELECT 1 FROM pg_roles WHERE oid=predicate_oid AND rolcanlogin)
        OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member IN (runtime_oid,predicate_oid) OR roleid=predicate_oid)
        OR EXISTS (SELECT 1 FROM pg_class WHERE relowner IN (runtime_oid,predicate_oid))
        OR EXISTS (SELECT 1 FROM pg_namespace WHERE nspowner IN (runtime_oid,predicate_oid))
        OR EXISTS (SELECT 1 FROM pg_proc WHERE proowner IN (runtime_oid,predicate_oid)) THEN
        RAISE EXCEPTION 'document_rls_role_unsafe';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='{schema}'
        AND c.relname IN ('documents_document','documents_documentversion','ingestion_contentchunk')) THEN
        RAISE EXCEPTION 'document_rls_existing_policy';
    END IF;
    IF (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='{schema}' AND c.relname IN
        ('documents_document','documents_documentversion','ingestion_contentchunk')
        AND c.relkind='r' AND c.relowner=owner_oid)<>3 THEN
        RAISE EXCEPTION 'document_rls_table_owner_invalid';
    END IF;
END $mra$;""",
        f'GRANT USAGE ON SCHEMA {namespace} TO {predicate};',
    ]
    for table in function['dependencies']:
        columns = ','.join(_identifier(column) for column in READ_POLICY_COLUMNS[table])
        statements.append(f'GRANT SELECT ({columns}) ON {namespace}.{_identifier(table)} TO {predicate};')
    statements.append(function['definition'])
    statements.extend([
        f'ALTER FUNCTION {namespace}.mra_document_read(text,bigint) OWNER TO {predicate};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_document_read(text,bigint) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_document_read(text,bigint) TO {runtime};',
    ])
    for table, kind in zip(READ_POLICY_TABLES, ('document', 'version', 'chunk')):
        relation = f'{namespace}.{_identifier(table)}'
        statements.extend([
            f'ALTER TABLE {relation} ENABLE ROW LEVEL SECURITY;',
            f'ALTER TABLE {relation} FORCE ROW LEVEL SECURITY;',
            f'CREATE POLICY mra_read_metadata ON {relation} FOR SELECT TO {predicate} USING (true);',
            f"CREATE POLICY mra_read_subject ON {relation} FOR SELECT TO {runtime} "
            f"USING ({namespace}.mra_document_read('{kind}', id));",
            f'REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON {relation} FROM {runtime}, PUBLIC;',
        ])
    statements.extend(['COMMIT;', '-- Run exact installation/role verification before any pilot traffic.'])
    source = '\n'.join(statements) + '\n'
    return {**function, 'sql': source, 'sha256': hashlib.sha256(source.encode()).hexdigest(),
            'runtime_role': runtime_role, 'predicate_role': predicate_role, 'owner_role': owner_role,
            'database': database_name, 'schema': schema}
