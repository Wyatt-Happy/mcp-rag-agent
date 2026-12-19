"""Read-only inspection of the offline conversation mutation-guard artifacts.

Passing this artifact inspection is not permission to install or serve traffic:
row/action RLS, machine scopes and retention cleanup remain separate gates.
"""
from django.db import connections

from operations.database_roles import DatabaseRoleError, _identifier
from .write_policy import CONVERSATION_WRITE_TABLES, conversation_write_function
from .control_event_policy import conversation_control_event_function


def inspect_conversation_write_guard(*, runtime_role, owner_role, database_name,
                                     schema='public', using='default', control_role=None):
    for value in (runtime_role, owner_role, database_name, schema):
        _identifier(value)
    if runtime_role == owner_role:
        raise DatabaseRoleError('conversation_write_roles_must_be_separate')
    if control_role is not None:
        _identifier(control_role)
        if control_role in (runtime_role, owner_role):
            raise DatabaseRoleError('conversation_control_roles_must_be_separate')
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DatabaseRoleError('conversation_write_requires_postgresql')
    expected = conversation_write_function(schema=schema)
    checks = {}
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_user,session_user,current_database()')
        checks['connection_binding'] = cursor.fetchone() == (runtime_role, runtime_role, database_name)
        cursor.execute('SELECT oid,rolname,rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,'
                       'rolreplication,rolinherit FROM pg_catalog.pg_roles WHERE rolname=ANY(%s)',
                       [[runtime_role, owner_role]])
        roles = {row[1]: row for row in cursor.fetchall()}
        if len(roles) != 2:
            raise DatabaseRoleError('conversation_write_role_missing')
        runtime_oid, owner_oid = roles[runtime_role][0], roles[owner_role][0]
        checks['limited_runtime'] = not any(roles[runtime_role][2:])
        cursor.execute('SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members WHERE member=%s)',
                       [runtime_oid])
        checks['runtime_no_role_membership'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class WHERE relowner=%s)
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc WHERE proowner=%s)
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspowner=%s)
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_database WHERE datdba=%s)
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_type WHERE typowner=%s)
            AND NOT has_database_privilege(%s,current_database(),'CREATE')
            AND NOT has_database_privilege(%s,current_database(),'TEMP')
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE has_schema_privilege(%s,oid,'CREATE'))""",
                       [runtime_oid] * 5 + [runtime_role] * 3)
        checks['runtime_cannot_own_or_create'] = cursor.fetchone()[0]
        cursor.execute("SELECT current_setting('server_version_num')::integer")
        if cursor.fetchone()[0] < 150000:
            raise DatabaseRoleError('conversation_write_inspection_requires_postgresql_15')
        cursor.execute("SELECT NOT has_parameter_privilege(%s,'session_replication_role','SET')",
                       [runtime_role])
        checks['no_trigger_bypass_parameter'] = cursor.fetchone()[0]
        cursor.execute("""SELECT p.oid,p.prosrc,p.proowner,l.lanname,p.provolatile,p.proparallel,
            p.proleakproof,p.prosecdef,p.proisstrict,p.proconfig,p.proargnames,p.prorettype,
            p.proargtypes::text,p.pronargs,p.pronargdefaults,p.prokind,p.proretset
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_language l ON l.oid=p.prolang
            WHERE n.nspname=%s AND p.proname='mra_conversation_write_guard'""", [schema])
        functions = cursor.fetchall()
        function_oid = functions[0][0] if len(functions) == 1 else 0
        checks['exact_function'] = len(functions) == 1 and functions[0][1:] == (
            '\n' + expected['body'] + '\n', owner_oid, 'plpgsql', 'v', 'u', False, False, False,
            ['search_path=pg_catalog, pg_temp'], None, 2279, '', 0, 0, 'f', False)
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p,
            LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
            WHERE p.oid=%s AND a.grantee<>%s)""", [function_oid, owner_oid])
        checks['function_owner_only_acl'] = function_oid != 0 and cursor.fetchone()[0]
        cursor.execute("""SELECT c.oid,c.relname,c.relkind,c.relowner,
            has_table_privilege(%s,c.oid,'DELETE'),has_table_privilege(%s,c.oid,'TRUNCATE'),
            has_table_privilege(%s,c.oid,'TRIGGER'),has_table_privilege(%s,c.oid,'REFERENCES'),
            has_any_column_privilege(%s,c.oid,'UPDATE'),has_any_column_privilege(%s,c.oid,'REFERENCES')
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s)""",
                       [runtime_role] * 6 + [schema, list(CONVERSATION_WRITE_TABLES)])
        tables = cursor.fetchall()
        checks['exact_tables_and_write_acl'] = (
            {row[1] for row in tables} == set(CONVERSATION_WRITE_TABLES)
            and all(row[2] == 'r' and row[3] == owner_oid and not any(row[4:8])
                    and not row[9] and (row[1] in CONVERSATION_WRITE_TABLES[:2] or not row[8])
                    for row in tables))
        cursor.execute("""SELECT t.tgrelid,t.tgname,t.tgfoid,t.tgtype,t.tgenabled,t.tgnargs,
            t.tgargs,t.tgattr::text,t.tgqual,t.tgconstraint,t.tgdeferrable,t.tginitdeferred,
            t.tgoldtable,t.tgnewtable,t.tgparentid
            FROM pg_catalog.pg_trigger t WHERE NOT t.tgisinternal AND t.tgrelid=ANY(%s::oid[])""",
                       [[row[0] for row in tables]])
        triggers = cursor.fetchall()
        event_oid = next((row[0] for row in tables if row[1] == 'conversation_streamevent'), 0)
        event_guard_oid = 0
        if control_role is not None:
            event_guard = conversation_control_event_function(control_role=control_role, schema=schema)
            cursor.execute("""SELECT p.oid,p.prosrc,p.proowner,l.lanname,p.provolatile,p.proparallel,
                p.proleakproof,p.prosecdef,p.proisstrict,p.proconfig,p.proargnames,p.prorettype,
                p.proargtypes::text,p.pronargs,p.pronargdefaults,p.prokind,p.proretset
                FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                JOIN pg_catalog.pg_language l ON l.oid=p.prolang
                WHERE n.nspname=%s AND p.proname='mra_conversation_control_event_guard'""", [schema])
            event_functions = cursor.fetchall()
            event_guard_oid = event_functions[0][0] if len(event_functions) == 1 else 0
            checks['exact_receipt_insert_function'] = len(event_functions) == 1 and event_functions[0][1:] == (
                '\n'+event_guard['body']+'\n', owner_oid, 'plpgsql', 'v', 'u', False, False, False,
                ['search_path=pg_catalog, pg_temp'], None, 2279, '', 0, 0, 'f', False)
        checks['exact_triggers'] = (
            len(triggers) == len(CONVERSATION_WRITE_TABLES)+(control_role is not None)
            and {row[0] for row in triggers} == {row[0] for row in tables}
            and all((row[1:6] == ('mra_conversation_write_guard', function_oid, 27, 'A', 0)
                     or control_role is not None and row[0] == event_oid and event_guard_oid != 0
                     and row[1:6] == ('mra_conversation_control_event_guard', event_guard_oid, 7, 'A', 0))
                    and bytes(row[6]) == b''
                    and row[7:] == ('', None, 0, False, False, None, None, 0) for row in triggers))
    return {'format_version': 1, 'checks': checks, 'passed': all(checks.values()),
            'installed_verified_scope': 'mutation_guard_artifacts_only',
            'row_authorization_verified': False, 'cleanup_verified': False,
            'installation_allowed': False, 'production_eligible': False}
