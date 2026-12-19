"""Generate an operator-reviewed PostgreSQL role plan and inspect live ACLs.

This is not an RLS implementation or a production deployment operation.
No function in this module executes the generated privilege-changing plan.
"""
import hashlib
import re
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connections
from django.db.migrations.recorder import MigrationRecorder
from django.db.migrations.loader import MigrationLoader


APPEND_ONLY_MODELS = (
    'documents.StandardProofProjection',
    'documents.StandardProofRetentionEvent',
    'documents.StandardProofRetirement',
    'knowledge_bases.OrganizationAccessChange', 'knowledge_bases.ProjectAccessChange',
    'knowledge_bases.AccessChange', 'identity.ServiceAccountAudit',
    'identity.BreakGlassApproval', 'identity.BreakGlassEvent',
    'identity.MFAAuthenticationEvent', 'operations.ResourcePressureEvent',
    'operations.RecoveryObjectCheck', 'reviews.ReviewAttempt', 'reviews.AdapterReleaseEvent',
)


class DatabaseRoleError(ValueError):
    pass


def _identifier(value):
    if (not isinstance(value, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,62}', value)
            or value.lower().startswith('pg_')):
        raise DatabaseRoleError('database_role_identifier_invalid')
    return '"' + value + '"'


def _tables():
    tables = {model._meta.db_table for model in apps.get_models(include_auto_created=True)
              if model._meta.managed and not model._meta.proxy}
    tables.add('django_migrations')
    protected = {apps.get_model(label)._meta.db_table for label in APPEND_ONLY_MODELS}
    return sorted(tables), protected


def _sequence_columns():
    types = {'AutoField': 'int4', 'BigAutoField': 'int8', 'SmallAutoField': 'int2'}
    # Historical implicit M2M IDs can differ from the runtime app config's
    # default_auto_field. The committed migration graph defines the schema;
    # loading its final state is offline and does not open a database.
    state = MigrationLoader(None).project_state()
    models = [*state.apps.get_models(include_auto_created=True), MigrationRecorder.Migration]
    return sorted({(model._meta.db_table, field.column, types[field.get_internal_type()])
                   for model in models if model._meta.managed and not model._meta.proxy
                   for field in model._meta.local_fields if field.get_internal_type() in types})


def database_role_plan(*, runtime_role, owner_role, database_name, schema='public'):
    runtime, owner, database, namespace = map(
        _identifier, (runtime_role, owner_role, database_name, schema))
    if runtime_role == owner_role:
        raise DatabaseRoleError('database_roles_must_be_separate')
    tables, protected = _tables()
    expected = ','.join("'" + name + "'" for name in tables)
    # Identifier validation also excludes quotes from the literal bindings.
    statements = [
        '-- mcp-rag dedicated database/schema only. Review and apply with the offline owner.',
        '-- This plan contains no credentials and is never executed by its generator.',
        'BEGIN;', "SET LOCAL lock_timeout = '5s';", "SET LOCAL statement_timeout = '30s';",
        f"""DO $mra$
DECLARE runtime_oid oid; owner_oid oid; columns_sql text; item record;
BEGIN
    SELECT oid INTO runtime_oid FROM pg_roles WHERE rolname = '{runtime_role}';
    SELECT oid INTO owner_oid FROM pg_roles WHERE rolname = '{owner_role}';
    IF runtime_oid IS NULL OR owner_oid IS NULL OR current_database() <> '{database_name}' THEN
        RAISE EXCEPTION 'database_role_binding_invalid';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE oid = runtime_oid AND
        (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication OR rolinherit))
        OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = runtime_oid)
        OR EXISTS (SELECT 1 FROM pg_database WHERE datname = current_database() AND datdba = runtime_oid)
        OR EXISTS (SELECT 1 FROM pg_namespace WHERE nspowner = runtime_oid)
        OR EXISTS (SELECT 1 FROM pg_class WHERE relowner = runtime_oid)
        OR EXISTS (SELECT 1 FROM pg_proc WHERE proowner = runtime_oid)
        OR EXISTS (SELECT 1 FROM pg_type WHERE typowner = runtime_oid) THEN
        RAISE EXCEPTION 'database_runtime_role_unsafe';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = '{schema}' AND (nspowner = owner_oid
        OR (nspowner=(SELECT oid FROM pg_roles WHERE rolname='pg_database_owner')
            AND owner_oid=(SELECT datdba FROM pg_database WHERE datname=current_database()))))
        OR (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = '{schema}' AND c.relkind IN ('r','p','v','m','f')) <> {len(tables)}
        OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = '{schema}' AND c.relkind IN ('r','p','v','m','f')
            AND (c.relname NOT IN ({expected}) OR c.relkind NOT IN ('r','p') OR c.relowner <> owner_oid)) THEN
        RAISE EXCEPTION 'database_schema_inventory_mismatch';
    END IF;
    -- Table REVOKE alone does not remove separately granted column privileges.
    FOR item IN SELECT c.oid,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='{schema}' AND c.relkind IN ('r','p') LOOP
        SELECT string_agg(format('%I',attname), ',' ORDER BY attnum) INTO columns_sql
            FROM pg_attribute WHERE attrelid=item.oid AND attnum>0 AND NOT attisdropped;
        EXECUTE format('REVOKE SELECT (%s), INSERT (%s), UPDATE (%s), REFERENCES (%s) ON TABLE %I.%I FROM PUBLIC, %I',
            columns_sql,columns_sql,columns_sql,columns_sql,'{schema}',item.relname,'{runtime_role}');
    END LOOP;
END $mra$;""",
        f'REVOKE CREATE, TEMPORARY ON DATABASE {database} FROM PUBLIC, {runtime};',
        f'GRANT CONNECT ON DATABASE {database} TO {runtime};',
        f'REVOKE ALL ON SCHEMA {namespace} FROM PUBLIC, {runtime};',
        f'GRANT USAGE ON SCHEMA {namespace} TO {runtime};',
        f'REVOKE ALL ON ALL TABLES IN SCHEMA {namespace} FROM PUBLIC, {runtime};',
        f'REVOKE ALL ON ALL SEQUENCES IN SCHEMA {namespace} FROM PUBLIC, {runtime};',
        f'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {namespace} FROM PUBLIC, {runtime};',
        f'GRANT USAGE ON ALL SEQUENCES IN SCHEMA {namespace} TO {runtime};',
    ]
    for table in tables:
        privileges = ('SELECT' if table == 'django_migrations' else
                      'SELECT, INSERT' if table in protected else 'SELECT, INSERT, UPDATE, DELETE')
        statements.append(f'GRANT {privileges} ON TABLE {namespace}.{_identifier(table)} TO {runtime};')
    # Both global and schema defaults matter; a schema REVOKE cannot undo a
    # global default grant. New objects deliberately receive NO runtime grant.
    for scope in ('', f' IN SCHEMA {namespace}'):
        for kind in ('TABLES', 'SEQUENCES', 'FUNCTIONS'):
            statements.append(f'ALTER DEFAULT PRIVILEGES FOR ROLE {owner}{scope} '
                              f'REVOKE ALL ON {kind} FROM PUBLIC, {runtime};')
    statements.extend(['COMMIT;', '-- Run database_roles verify using the actual runtime login before opening traffic.'])
    sql = '\n'.join(statements) + '\n'
    return {'format_version': 1, 'runtime_role': runtime_role, 'owner_role': owner_role,
            'database': database_name, 'schema': schema, 'tables': tables,
            'append_only_tables': sorted(protected), 'autofield_columns': _sequence_columns(), 'sql': sql,
            'sha256': hashlib.sha256(sql.encode('utf-8')).hexdigest(),
            'rls_verified': False, 'production_eligible': False}


def _standard_guard_oids(cursor, *, schema, owner_oid, protected_oids):
    """Allow only the exact two migration guards, never arbitrary invoker code."""
    expected = {}
    for table, name, module, installer, delimiter, trigger_type in (
        ('documents_standardproofprojection', 'mra_standard_asset_guard',
         'documents.migrations.0017_standard_proof_retirement', 'install_standard_asset_guard', '$asset$', 31),
        ('documents_standardproofretirement', 'mra_standard_asset_guard',
         'documents.migrations.0017_standard_proof_retirement', 'install_standard_asset_guard', '$asset$', 31),
        ('documents_standardproofretentionevent', 'mra_standard_retention_event_guard',
         'documents.migrations.0015_standardproofretention', 'install_retention_event_guard', '$retention$', 27),
    ):
        # The fixed migration only emits DDL into this collector, not a cursor.
        statements = []
        collector = SimpleNamespace(connection=SimpleNamespace(vendor='postgresql'),
            execute=lambda statement, params=None: statements.append(statement))
        getattr(import_module(module), installer)(None, collector)
        parts = statements[0].split(delimiter)
        if (len(parts) != 3 or not statements[0].startswith(f'CREATE FUNCTION {name}() RETURNS trigger')):
            raise DatabaseRoleError('database_standard_guard_source_invalid')
        expected[(table, name)] = (trigger_type, parts[1])
    cursor.execute("""SELECT t.oid,c.relname,t.tgname,t.tgtype,p.prosrc,
        t.tgenabled='A' AND t.tgnargs=0 AND t.tgargs=''::bytea AND t.tgattr=''::int2vector
        AND t.tgqual IS NULL AND t.tgconstraint=0 AND t.tgconstrrelid=0 AND t.tgparentid=0
        AND NOT t.tgdeferrable AND NOT t.tginitdeferred
        AND c.relowner=%s AND n.nspname=%s AND p.proname=t.tgname AND fn.nspname=n.nspname
        AND p.proowner=c.relowner AND p.prokind='f' AND p.prorettype='pg_catalog.trigger'::regtype
        AND p.pronargs=0 AND p.pronargdefaults=0 AND p.proargtypes=''::oidvector
        AND p.proallargtypes IS NULL AND p.proargmodes IS NULL AND p.proargnames IS NULL
        AND p.provariadic=0 AND p.prosupport=0 AND p.protrftypes IS NULL
        AND p.prolang=(SELECT oid FROM pg_language WHERE lanname='plpgsql')
        AND NOT p.prosecdef AND NOT p.proisstrict AND NOT p.proleakproof
        AND p.provolatile='v' AND p.proparallel='u'
        AND p.proconfig=ARRAY['search_path=pg_catalog, pg_temp']::text[]
        AND p.proacl IS NOT NULL AND (SELECT count(*)=1 AND bool_and(
            a.grantee=p.proowner AND a.grantor=p.proowner
            AND a.privilege_type='EXECUTE' AND NOT a.is_grantable) FROM aclexplode(p.proacl) a)
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_proc p ON p.oid=t.tgfoid
        JOIN pg_namespace fn ON fn.oid=p.pronamespace
        WHERE NOT t.tgisinternal AND t.tgrelid=ANY(%s::oid[])""", [owner_oid, schema, protected_oids])
    allowed = []
    found = set()
    for oid, table, name, trigger_type, body, exact in cursor.fetchall():
        key = (table, name)
        if exact and expected.get(key) == (trigger_type, body) and key not in found:
            allowed.append(oid)
            found.add(key)
    return allowed, found == set(expected)


def inspect_database_role(*, runtime_role, owner_role, database_name, schema='public', using='default',
                          document_predicate_role=None):
    for value in (runtime_role, owner_role, database_name, schema):
        _identifier(value)
    if runtime_role == owner_role:
        raise DatabaseRoleError('database_roles_must_be_separate')
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DatabaseRoleError('database_role_requires_postgresql')
    tables, protected = _tables()
    checks = {}
    readonly = {'django_migrations'}
    allowed_definer_oid = 0
    if document_predicate_role is not None:
        from documents.rls_inspection import inspect_document_rls
        from documents.rls_policy import READ_POLICY_TABLES
        pilot = inspect_document_rls(runtime_role=runtime_role, owner_role=owner_role,
            predicate_role=document_predicate_role, database_name=database_name, schema=schema, using=using)
        checks['document_rls_exact_installation'] = pilot['passed']
        if pilot['passed']:
            allowed_definer_oid = pilot['function_oid']
            readonly.update(READ_POLICY_TABLES)
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_user, session_user, current_database()')
        current, session, database = cursor.fetchone()
        checks['runtime_login_binding'] = current == session == runtime_role
        checks['database_binding'] = database == database_name
        cursor.execute('SELECT oid, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, '
                       'rolreplication, rolinherit FROM pg_roles WHERE rolname=%s', [runtime_role])
        role = cursor.fetchone()
        cursor.execute('SELECT oid FROM pg_roles WHERE rolname=%s', [owner_role])
        owner = cursor.fetchone()
        if role is None or owner is None:
            raise DatabaseRoleError('database_role_binding_invalid')
        role_oid, owner_oid = role[0], owner[0]
        checks['runtime_attributes'] = not any(role[1:])
        cursor.execute('SELECT NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=%s)', [role_oid])
        checks['no_role_membership'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_database WHERE datname=current_database() AND datdba=%s)
            AND NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspowner=%s)
            AND NOT EXISTS (SELECT 1 FROM pg_class WHERE relowner=%s)
            AND NOT EXISTS (SELECT 1 FROM pg_proc WHERE proowner=%s)
            AND NOT EXISTS (SELECT 1 FROM pg_type WHERE typowner=%s)""", [role_oid] * 5)
        checks['runtime_owns_no_objects'] = cursor.fetchone()[0]
        cursor.execute("SELECT NOT has_database_privilege(%s, current_database(), 'CREATE') "
                       "AND NOT has_database_privilege(%s, current_database(), 'TEMP')", [runtime_role] * 2)
        checks['no_database_ddl_or_temp'] = cursor.fetchone()[0]
        cursor.execute("SELECT NOT EXISTS (SELECT 1 FROM pg_namespace WHERE has_schema_privilege(%s,oid,'CREATE'))",
                       [runtime_role])
        checks['no_schema_create'] = cursor.fetchone()[0]
        cursor.execute("""SELECT (nspowner=%s OR (nspowner=(SELECT oid FROM pg_roles WHERE rolname='pg_database_owner')
            AND %s=(SELECT datdba FROM pg_database WHERE datname=current_database())))
            AND has_schema_privilege(%s,oid,'USAGE') FROM pg_namespace WHERE nspname=%s""",
                       [owner_oid, owner_oid, runtime_role, schema])
        namespace = cursor.fetchone()
        checks['schema_binding'] = bool(namespace and namespace[0])
        cursor.execute("""SELECT c.oid,c.relname,c.relkind,c.relowner,
            has_table_privilege(%s,c.oid,'SELECT'),has_table_privilege(%s,c.oid,'INSERT'),
            has_table_privilege(%s,c.oid,'UPDATE'),has_table_privilege(%s,c.oid,'DELETE'),
            has_table_privilege(%s,c.oid,'TRUNCATE'),has_table_privilege(%s,c.oid,'REFERENCES'),
            has_table_privilege(%s,c.oid,'TRIGGER'),has_any_column_privilege(%s,c.oid,'UPDATE'),
            has_any_column_privilege(%s,c.oid,'REFERENCES'),has_any_column_privilege(%s,c.oid,'INSERT')
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relkind IN ('r','p','v','m','f')""", [runtime_role] * 10 + [schema])
        rows = cursor.fetchall()
        checks['table_inventory_exact'] = ({row[1] for row in rows} == set(tables)
                                           and all(row[2] in ('r', 'p') and row[3] == owner_oid for row in rows))
        checks['table_privileges'] = all(
            row[4] and (not any(row[5:]) if row[1] in readonly else
                        row[5] and not any(row[6:13]) if row[1] in protected else
                        all(row[5:8]) and not any(row[8:11]) and not row[12]) for row in rows)
        protected_oids = [row[0] for row in rows if row[1] in protected]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind IN ('r','p','v','m','f') AND n.nspname<>%s
            AND (has_table_privilege(%s,c.oid,'INSERT') OR has_table_privilege(%s,c.oid,'DELETE')
                 OR has_table_privilege(%s,c.oid,'TRUNCATE') OR has_table_privilege(%s,c.oid,'TRIGGER')
                 OR has_any_column_privilege(%s,c.oid,'INSERT') OR has_any_column_privilege(%s,c.oid,'REFERENCES')
                 OR ((has_table_privilege(%s,c.oid,'UPDATE') OR has_any_column_privilege(%s,c.oid,'UPDATE'))
                     AND NOT (n.nspname='pg_catalog' AND c.relname='pg_settings' AND c.relkind='v' AND c.oid<16384))))""",
                       [schema] + [runtime_role] * 8)
        checks['no_other_writable_relations'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
                LATERAL aclexplode(c.relacl) a
            WHERE n.nspname=%s AND a.grantee IN (0,%s) AND a.is_grantable)
            AND NOT EXISTS (SELECT 1 FROM pg_attribute t JOIN pg_class c ON c.oid=t.attrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace, LATERAL aclexplode(t.attacl) a
                WHERE n.nspname=%s AND a.grantee IN (0,%s) AND a.is_grantable)""",
                       [schema, role_oid, schema, role_oid])
        checks['no_grant_options'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
                LATERAL aclexplode(c.relacl) a WHERE n.nspname=%s AND a.grantee=0)
            AND NOT EXISTS (SELECT 1 FROM pg_attribute t JOIN pg_class c ON c.oid=t.attrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace, LATERAL aclexplode(t.attacl) a
                WHERE n.nspname=%s AND a.grantee=0)
            AND NOT EXISTS (SELECT 1 FROM pg_namespace n, LATERAL aclexplode(n.nspacl) a
                WHERE n.nspname=%s AND a.grantee=0)
            AND NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace,
                LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
                WHERE n.nspname=%s AND a.grantee=0)
            AND NOT EXISTS (SELECT 1 FROM pg_database d,
                LATERAL aclexplode(COALESCE(d.datacl,acldefault('d',d.datdba))) a
                WHERE d.datname=current_database() AND a.grantee=0 AND a.privilege_type<>'CONNECT')""",
                       [schema] * 4)
        checks['no_public_project_privileges'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relkind='S' AND
            (c.relowner<>%s OR NOT has_sequence_privilege(%s,c.oid,'USAGE')
             OR has_sequence_privilege(%s,c.oid,'UPDATE') OR has_sequence_privilege(%s,c.oid,'SELECT')))""",
                       [schema, owner_oid] + [runtime_role] * 3)
        checks['sequences_usage_only'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind='S' AND n.nspname<>%s AND (has_sequence_privilege(%s,c.oid,'USAGE')
                OR has_sequence_privilege(%s,c.oid,'SELECT') OR has_sequence_privilege(%s,c.oid,'UPDATE')))""",
                       [schema] + [runtime_role] * 3)
        checks['no_external_sequence_access'] = cursor.fetchone()[0]
        columns = _sequence_columns()
        cursor.execute("""SELECT e.table_name,e.column_name,COALESCE(
            a.attnotnull AND a.atttypid=('pg_catalog.'||e.type_name)::regtype
            AND EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conrelid=c.oid
                AND k.contype='p' AND k.conkey=ARRAY[a.attnum]::smallint[])
            AND s.relkind='S' AND s.relnamespace=n.oid AND s.relowner=%s
            AND has_sequence_privilege(%s,s.oid,'USAGE')
            AND NOT has_sequence_privilege(%s,s.oid,'SELECT') AND NOT has_sequence_privilege(%s,s.oid,'UPDATE')
            AND ((a.attidentity IN ('a','d') AND d.oid IS NULL)
                OR (a.attidentity='' AND pg_get_expr(d.adbin,d.adrelid)=
                    format('nextval(%%L::regclass)',s.oid::regclass::text))),false)
            FROM unnest(%s::text[],%s::text[],%s::text[]) e(table_name,column_name,type_name)
            LEFT JOIN pg_namespace n ON n.nspname=%s
            LEFT JOIN pg_class c ON c.relnamespace=n.oid AND c.relname=e.table_name
            LEFT JOIN pg_attribute a ON a.attrelid=c.oid AND a.attname=e.column_name
                AND a.attnum>0 AND NOT a.attisdropped
            LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
            LEFT JOIN pg_class s ON s.oid=CASE WHEN c.oid IS NOT NULL AND a.attnum IS NOT NULL
                THEN pg_get_serial_sequence(format('%%I.%%I',n.nspname,c.relname),a.attname)::regclass END""",
                       [owner_oid] + [runtime_role] * 3
                       + [[entry[index] for entry in columns] for index in range(3)] + [schema])
        bindings = cursor.fetchall()
        checks['autofield_sequence_bindings'] = len(bindings) == len(columns) and all(row[2] for row in bindings)
        # No namespace is a provenance proof. Reject all SECURITY DEFINER
        # code, including functions installed into a system-named schema.
        # Even revoked direct EXECUTE can leave trigger/operator paths.
        cursor.execute('SELECT NOT EXISTS (SELECT 1 FROM pg_proc WHERE prosecdef AND oid<>%s)',
                       [allowed_definer_oid])
        checks['no_user_security_definers'] = cursor.fetchone()[0]
        guard_oids, guards_exact = _standard_guard_oids(
            cursor, schema=schema, owner_oid=owner_oid, protected_oids=protected_oids)
        checks['standard_append_only_guards_exact'] = guards_exact
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_trigger t WHERE NOT t.tgisinternal
            AND t.tgenabled<>'D' AND t.tgrelid=ANY(%s::oid[]) AND t.oid<>ALL(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_constraint WHERE contype='f' AND conrelid=ANY(%s::oid[])
                AND (confdeltype NOT IN ('a','r') OR confupdtype NOT IN ('a','r')))
            AND NOT EXISTS (SELECT 1 FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class
                JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE r.rulename<>'_RETURN' AND (has_table_privilege(%s,c.oid,'INSERT')
                    OR has_table_privilege(%s,c.oid,'UPDATE') OR has_table_privilege(%s,c.oid,'DELETE'))
                AND NOT (n.nspname='pg_catalog' AND c.relname='pg_settings' AND c.relkind='v' AND c.oid<16384
                    AND r.oid<16384 AND r.rulename IN ('pg_settings_n','pg_settings_u')))""",
                       [protected_oids, guard_oids, protected_oids] + [runtime_role] * 3)
        checks['no_audit_trigger_fk_rule_bypass'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (
            SELECT 1 FROM (VALUES ('r'::"char"),('S'::"char"),('f'::"char")) k(kind)
            LEFT JOIN pg_default_acl d ON d.defaclrole=%s AND d.defaclnamespace=0 AND d.defaclobjtype=k.kind
            CROSS JOIN LATERAL aclexplode(COALESCE(d.defaclacl,acldefault(k.kind,%s))) a
            WHERE a.grantee IN (0,%s)) AND NOT EXISTS (
            SELECT 1 FROM pg_default_acl d JOIN pg_namespace n ON n.oid=d.defaclnamespace,
                LATERAL aclexplode(d.defaclacl) a
            WHERE d.defaclrole=%s AND n.nspname=%s AND d.defaclobjtype IN ('r','S','f')
                AND a.grantee IN (0,%s))""", [owner_oid, owner_oid, role_oid, owner_oid, schema, role_oid])
        checks['future_objects_default_deny'] = cursor.fetchone()[0]
    return {'format_version': 1, 'runtime_role': runtime_role, 'owner_role': owner_role,
            'database': database, 'schema': schema, 'checks': checks,
            'passed': all(checks.values()), 'rls_verified': False, 'production_eligible': False}
