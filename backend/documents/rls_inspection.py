"""Exact installed artifact checks for the isolated document read pilot."""
import re

from django.db import connections
from django.db.migrations.loader import MigrationLoader

from operations.database_roles import DatabaseRoleError, _identifier
from .rls_policy import READ_POLICY_COLUMNS, READ_POLICY_TABLES, document_read_function


def _dependency_column_types(connection, dependencies):
    # Use the committed migration state, including historical auth FK types;
    # neither the live database nor the runtime model is the baseline.
    native_types = {
        'boolean': (16, -1, 0), 'smallint': (21, -1, 0),
        'integer': (23, -1, 0), 'bigint': (20, -1, 0),
        'text': (25, -1, 100), 'jsonb': (3802, -1, 0),
        'timestamp with time zone': (1184, -1, 0),
    }
    expected = {}
    state = MigrationLoader(None).project_state()
    for model in state.apps.get_models(include_auto_created=True):
        table = model._meta.db_table
        if table not in dependencies:
            continue
        for field in model._meta.local_fields:
            if field.column not in READ_POLICY_COLUMNS[table]:
                continue
            parameters = field.db_parameters(connection=connection)
            database_type = parameters['type']
            varchar = re.fullmatch(r'varchar\(([1-9][0-9]*)\)', database_type or '')
            signature = ((1043, int(varchar[1]) + 4, 100) if varchar
                         else native_types.get(database_type))
            if signature is None or parameters.get('collation') is not None:
                raise DatabaseRoleError('document_rls_dependency_type_unsupported')
            expected[(table, field.column)] = (*signature, not field.null)
    if set(expected) != {(table, column) for table in dependencies for column in READ_POLICY_COLUMNS[table]}:
        raise DatabaseRoleError('document_rls_dependency_columns_unknown')
    return expected


def inspect_document_rls(*, runtime_role, predicate_role, owner_role, database_name,
                         schema='public', using='default'):
    for value in (runtime_role, predicate_role, owner_role, database_name, schema):
        _identifier(value)
    if len({runtime_role, predicate_role, owner_role}) != 3:
        raise DatabaseRoleError('document_rls_roles_must_be_separate')
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DatabaseRoleError('document_rls_requires_postgresql')
    expected = document_read_function(schema=schema, using=using)
    checks = {}
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_user,session_user,current_database()')
        checks['connection_binding'] = cursor.fetchone() == (runtime_role, runtime_role, database_name)
        cursor.execute('SELECT oid,rolname,rolcanlogin,rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,'
                       'rolreplication,rolinherit FROM pg_roles WHERE rolname=ANY(%s)',
                       [[runtime_role, predicate_role, owner_role]])
        roles = {row[1]: row for row in cursor.fetchall()}
        if len(roles) != 3:
            raise DatabaseRoleError('document_rls_role_binding_invalid')
        runtime_oid, predicate_oid, owner_oid = (roles[name][0] for name in (runtime_role, predicate_role, owner_role))
        checks['limited_roles'] = (not any(roles[runtime_role][3:]) and not any(roles[predicate_role][2:]))
        cursor.execute('SELECT NOT EXISTS (SELECT 1 FROM pg_auth_members '
                       'WHERE member=ANY(%s::oid[]) OR roleid=%s)', [[runtime_oid, predicate_oid], predicate_oid])
        checks['no_predicate_role_inheritance'] = cursor.fetchone()[0]
        cursor.execute("""SELECT p.oid,p.prosrc,p.proowner,l.lanname,p.provolatile,p.proparallel,
            p.proleakproof,p.prosecdef,p.proisstrict,p.proconfig,p.proargnames,p.prorettype=16,
            p.proargtypes::text,p.pronargs,p.pronargdefaults,p.prokind,p.proretset
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_language l ON l.oid=p.prolang
            WHERE n.nspname=%s AND p.proname='mra_document_read'""", [schema])
        functions = cursor.fetchall()
        function_oid = functions[0][0] if len(functions) == 1 else 0
        checks['exact_function'] = (len(functions) == 1 and functions[0][1:] == (
            '\n' + expected['body'] + '\n', predicate_oid, 'plpgsql', 's', 'u', False, True, False,
            ['search_path=pg_catalog, pg_temp'], ['mra_kind', 'mra_resource'], True,
            '25 20', 2, 0, 'f', False))
        cursor.execute('SELECT NOT EXISTS (SELECT 1 FROM pg_proc WHERE prosecdef AND oid<>%s)', [function_oid])
        checks['no_other_definers'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_proc p,
            LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
            WHERE p.oid=%s AND (a.grantee NOT IN (%s,%s) OR a.privilege_type<>'EXECUTE' OR a.is_grantable))
            AND CASE WHEN %s=0 THEN false ELSE has_function_privilege(%s,%s,'EXECUTE') END""",
                       [function_oid, predicate_oid, runtime_oid, function_oid, runtime_role, function_oid])
        checks['exact_function_acl'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_class WHERE relowner=ANY(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspowner=ANY(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_database WHERE datdba=ANY(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_proc WHERE proowner=%s AND oid<>%s)
            AND NOT EXISTS (SELECT 1 FROM pg_type WHERE typowner=%s)
            AND NOT has_database_privilege(%s,current_database(),'CREATE')
            AND NOT has_database_privilege(%s,current_database(),'TEMP')
            AND NOT EXISTS (SELECT 1 FROM pg_namespace WHERE has_schema_privilege(%s,oid,'CREATE'))""",
                       [[runtime_oid, predicate_oid]] * 3 + [predicate_oid, function_oid, predicate_oid] + [predicate_role] * 3)
        checks['predicate_cannot_own_or_create_data'] = cursor.fetchone()[0]
        cursor.execute("""SELECT c.oid,c.relname,c.relkind,c.relowner,c.relrowsecurity,c.relforcerowsecurity
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s)""", [schema, expected['dependencies']])
        relations = cursor.fetchall()
        checks['exact_base_dependencies'] = (
            {row[1] for row in relations} == set(expected['dependencies'])
            and all(row[2] == 'r' and row[3] == owner_oid
                    and (row[4] and row[5] if row[1] in READ_POLICY_TABLES else not row[4]) for row in relations))
        expected_types = _dependency_column_types(connection, expected['dependencies'])
        cursor.execute("""SELECT c.relname,a.attname,a.atttypid,a.atttypmod,a.attcollation,a.attnotnull
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped""",
                       [schema, expected['dependencies']])
        actual_types = {(row[0], row[1]): row[2:] for row in cursor.fetchall()
                        if (row[0], row[1]) in expected_types}
        checks['exact_dependency_column_types'] = actual_types == expected_types
        # The fixed search_path trusts bootstrap operators/functions only.
        # A newly created pg_catalog overload is not native merely by name.
        cursor.execute("""SELECT NOT EXISTS (
            SELECT 1 FROM pg_operator o JOIN pg_namespace n ON n.oid=o.oprnamespace
            WHERE n.nspname='pg_catalog' AND (o.oid>=16384 OR o.oprcode::oid>=16384))
            AND NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                WHERE n.nspname='pg_catalog' AND p.oid>=16384)
            AND NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
                WHERE n.nspname='pg_catalog' AND t.oid>=16384)
            AND NOT EXISTS (SELECT 1 FROM pg_cast WHERE oid>=16384
                AND (castsource=ANY(%s::oid[]) OR casttarget=ANY(%s::oid[])))""",
                       [[16, 20, 21, 23, 25, 1043, 1184, 3802]] * 2)
        checks['native_predicate_resolution'] = cursor.fetchone()[0]
        cursor.execute("""SELECT c.relname,a.attname,has_column_privilege(%s,c.oid,a.attnum,'SELECT'),
            has_column_privilege(%s,c.oid,a.attnum,'INSERT'),has_column_privilege(%s,c.oid,a.attnum,'UPDATE'),
            has_column_privilege(%s,c.oid,a.attnum,'REFERENCES'),a.attgenerated
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relkind IN ('r','p','v','m','f') AND a.attnum>0 AND NOT a.attisdropped""",
                       [predicate_role] * 4 + [schema])
        columns = cursor.fetchall()
        allowed = {(table, column) for table in expected['dependencies'] for column in READ_POLICY_COLUMNS[table]}
        checks['metadata_columns_only'] = (
            allowed <= {(row[0], row[1]) for row in columns}
            and all(row[2] == ((row[0], row[1]) in allowed) and not any(row[3:]) for row in columns))
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relkind IN ('r','p','v','m','f') AND
            (has_table_privilege(%s,c.oid,'DELETE') OR has_table_privilege(%s,c.oid,'TRUNCATE')
             OR has_table_privilege(%s,c.oid,'TRIGGER') OR has_table_privilege(%s,c.oid,'SELECT')))
            AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind='S' AND (has_sequence_privilege(%s,c.oid,'USAGE')
                OR has_sequence_privilege(%s,c.oid,'SELECT') OR has_sequence_privilege(%s,c.oid,'UPDATE')))""",
                       [schema] + [predicate_role] * 7)
        checks['no_predicate_table_or_sequence_privileges'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname<>%s
            AND NOT (n.nspname IN ('pg_catalog','information_schema') AND c.oid<16384)
            AND c.relkind IN ('r','p','v','m','f') AND
            (has_any_column_privilege(%s,c.oid,'SELECT') OR has_any_column_privilege(%s,c.oid,'INSERT')
             OR has_any_column_privilege(%s,c.oid,'UPDATE') OR has_any_column_privilege(%s,c.oid,'REFERENCES')
             OR has_table_privilege(%s,c.oid,'DELETE') OR has_table_privilege(%s,c.oid,'TRUNCATE')
             OR has_table_privilege(%s,c.oid,'TRIGGER')))
            AND NOT EXISTS (SELECT 1 FROM pg_trigger WHERE NOT tgisinternal AND tgenabled<>'D'
                AND tgrelid=ANY(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_rewrite WHERE rulename<>'_RETURN' AND ev_class=ANY(%s::oid[]))""",
                       [schema] + [predicate_role] * 7 + [[row[0] for row in relations]] * 2)
        checks['no_external_metadata_or_dependency_hooks'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (
            SELECT 1 FROM pg_class c, LATERAL aclexplode(c.relacl) a
            WHERE a.grantee=%s AND a.is_grantable)
            AND NOT EXISTS (SELECT 1 FROM pg_attribute c, LATERAL aclexplode(c.attacl) a
                WHERE a.grantee=%s AND a.is_grantable)
            AND NOT EXISTS (SELECT 1 FROM pg_namespace n, LATERAL aclexplode(n.nspacl) a
                WHERE a.grantee=%s AND a.is_grantable)
            AND NOT EXISTS (SELECT 1 FROM pg_database d, LATERAL aclexplode(d.datacl) a
                WHERE a.grantee=%s AND a.is_grantable)""", [predicate_oid] * 4)
        checks['predicate_cannot_delegate_privileges'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND
            (has_any_column_privilege(%s,c.oid,'INSERT') OR has_any_column_privilege(%s,c.oid,'UPDATE')
             OR has_any_column_privilege(%s,c.oid,'REFERENCES') OR has_table_privilege(%s,c.oid,'DELETE')
             OR has_table_privilege(%s,c.oid,'TRUNCATE') OR has_table_privilege(%s,c.oid,'TRIGGER')
             OR NOT has_table_privilege(%s,c.oid,'SELECT')))
            AND NOT has_database_privilege(%s,current_database(),'TEMP')
            AND NOT has_database_privilege(%s,current_database(),'CREATE')
            AND NOT EXISTS (SELECT 1 FROM pg_namespace WHERE has_schema_privilege(%s,oid,'CREATE'))""",
                       [schema, list(READ_POLICY_TABLES)] + [runtime_role] * 10)
        checks['runtime_protected_tables_readonly'] = cursor.fetchone()[0]
        cursor.execute("""SELECT c.relname,p.polname,p.polcmd,p.polpermissive,p.polroles,
            pg_get_expr(p.polqual,p.polrelid),p.polwithcheck IS NULL
            FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s)""", [schema, list(READ_POLICY_TABLES)])
        policies = cursor.fetchall()
        policy_expected = set()
        for table, kind in zip(READ_POLICY_TABLES, ('document', 'version', 'chunk')):
            policy_expected.add((table, 'mra_read_metadata', 'r', True, (predicate_oid,), 'true', True))
            policy_expected.add((table, 'mra_read_subject', 'r', True, (runtime_oid,),
                                 f"mra_document_read('{kind}'::text, id)", True))
        normalized = set()
        for table, name, command, permissive, role_ids, expression, no_check in policies:
            prefix = _identifier(schema) + '.'
            if expression and expression.startswith(prefix):
                expression = expression[len(prefix):]
            elif expression and expression.startswith(schema + '.'):
                expression = expression[len(schema) + 1:]
            normalized.add((table, name, command, permissive, tuple(role_ids), expression, no_check))
        checks['exact_select_only_policies'] = normalized == policy_expected
    return {'checks': checks, 'passed': all(checks.values()), 'function_oid': function_oid,
            'function_sha256': expected['sha256'], 'production_eligible': False}
