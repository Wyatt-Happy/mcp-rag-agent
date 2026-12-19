"""Read-only checks of the fixed control definer, column ACLs and task guard.

This artifact boundary does not verify dependency RLS, an execution entry or
retention cleanup. All installation and production flags remain false.
"""
import re

from django.db import connections
from django.db.migrations.loader import MigrationLoader

from operations.database_roles import DatabaseRoleError, _identifier
from .control_policy import CONTROL_PROCEDURE_COLUMNS, conversation_control_function
from .write_policy import conversation_write_function
from .control_event_policy import conversation_control_event_function


CONTROL_UPDATE_COLUMNS = {
    'conversation_conversationcontroltask': ('id',),
    'identity_serviceaccount': ('id',),
    'conversation_conversationrun': ('status', 'error_code', 'completed_at', 'last_event_sequence'),
    'operations_quotareservation': ('state', 'actual_amount', 'settled_at'),
    'operations_quotabucket': ('reserved', 'consumed', 'updated_at'),
}
CONTROL_INSERT_COLUMNS = {'conversation_streamevent': ('run_id', 'sequence', 'event_type', 'payload', 'created_at')}


def _control_column_types(connection):
    native = {'boolean': (16, -1, 0), 'smallint': (21, -1, 0), 'integer': (23, -1, 0),
              'bigint': (20, -1, 0), 'text': (25, -1, 100), 'jsonb': (3802, -1, 0),
              'uuid': (2950, -1, 0), 'timestamp with time zone': (1184, -1, 0)}
    expected = {}
    for model in MigrationLoader(None).project_state().apps.get_models():
        table = model._meta.db_table
        columns = set(CONTROL_PROCEDURE_COLUMNS.get(table, ())) | set(CONTROL_UPDATE_COLUMNS.get(table, ()))
        for field in model._meta.local_fields:
            if field.column not in columns:
                continue
            parameters = field.db_parameters(connection=connection)
            varchar = re.fullmatch(r'varchar\(([1-9][0-9]*)\)', parameters['type'] or '')
            signature = ((1043, int(varchar[1])+4, 100) if varchar else native.get(parameters['type']))
            if signature is None or parameters.get('collation') is not None:
                raise DatabaseRoleError('conversation_control_column_type_unsupported')
            expected[(table, field.column)] = (*signature, not field.null)
    if set(expected) != {(table, column) for table in CONTROL_PROCEDURE_COLUMNS
                         for column in set(CONTROL_PROCEDURE_COLUMNS[table]) | set(CONTROL_UPDATE_COLUMNS.get(table, ()))}:
        raise DatabaseRoleError('conversation_control_columns_unknown')
    return expected


def inspect_conversation_control(*, runtime_role, control_role, owner_role,
                                 database_name, schema='public', using='default'):
    for value in (runtime_role, control_role, owner_role, database_name, schema):
        _identifier(value)
    if len({runtime_role, control_role, owner_role}) != 3:
        raise DatabaseRoleError('conversation_control_roles_must_be_separate')
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DatabaseRoleError('conversation_control_requires_postgresql')
    checks = {}
    expected = conversation_control_function(schema=schema)
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_user,session_user,current_database()')
        checks['connection_binding'] = cursor.fetchone() == (runtime_role, runtime_role, database_name)
        cursor.execute('SELECT oid,rolname,rolcanlogin,rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,'
                       'rolreplication,rolinherit FROM pg_catalog.pg_roles WHERE rolname=ANY(%s)',
                       [[runtime_role, control_role, owner_role]])
        roles = {row[1]: row for row in cursor.fetchall()}
        if len(roles) != 3:
            raise DatabaseRoleError('conversation_control_role_missing')
        runtime_oid, control_oid, owner_oid = (roles[name][0] for name in (runtime_role, control_role, owner_role))
        checks['limited_roles'] = not any(roles[runtime_role][3:]) and not any(roles[control_role][2:])
        cursor.execute('SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members WHERE member=ANY(%s::oid[]) '
                       'OR roleid=%s)', [[runtime_oid, control_oid], control_oid])
        checks['no_control_role_membership'] = cursor.fetchone()[0]
        cursor.execute("""SELECT p.oid,p.prosrc,p.proowner,l.lanname,p.provolatile,p.proparallel,
            p.proleakproof,p.prosecdef,p.proisstrict,p.proconfig,p.proargnames,p.prorettype,
            p.proargtypes::text,p.pronargs,p.pronargdefaults,p.prokind,p.proretset
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_language l ON l.oid=p.prolang
            WHERE n.nspname=%s AND p.proname='mra_conversation_control'""", [schema])
        functions = cursor.fetchall()
        function_oid = functions[0][0] if len(functions) == 1 else 0
        checks['exact_function'] = len(functions) == 1 and functions[0][1:] == (
            '\n' + expected['body'] + '\n', control_oid, 'plpgsql', 'v', 'u', False, True, False,
            ['search_path=pg_catalog, pg_temp', 'TimeZone=UTC'], ['mra_task'], 3802, '2950', 1, 0, 'f', False)
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p,
            LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
            WHERE p.oid=%s AND (a.grantee NOT IN (%s,%s) OR a.privilege_type<>'EXECUTE' OR a.is_grantable))
            AND CASE WHEN %s=0 THEN false ELSE has_function_privilege(%s,%s,'EXECUTE') END""",
                       [function_oid, runtime_oid, control_oid, function_oid, runtime_role, function_oid])
        checks['exact_function_acl'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class WHERE relowner=ANY(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspowner=ANY(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_database WHERE datdba=ANY(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_type WHERE typowner=ANY(%s::oid[]))
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc WHERE proowner=%s AND oid<>%s)
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc WHERE proowner=%s)
            AND NOT has_database_privilege(%s,current_database(),'CREATE')
            AND NOT has_database_privilege(%s,current_database(),'TEMP')
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE has_schema_privilege(%s,oid,'CREATE'))""",
                       [[runtime_oid, control_oid]] * 4 + [control_oid, function_oid, runtime_oid] + [control_role] * 3)
        checks['control_cannot_own_or_create_data'] = cursor.fetchone()[0]
        cursor.execute("""SELECT c.oid,c.relname,c.relkind,c.relowner
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s)""", [schema, list(CONTROL_PROCEDURE_COLUMNS)])
        tables = cursor.fetchall()
        checks['exact_dependency_tables'] = (
            {row[1] for row in tables} == set(CONTROL_PROCEDURE_COLUMNS)
            and all(row[2] == 'r' and row[3] == owner_oid for row in tables))
        expected_types = _control_column_types(connection)
        cursor.execute("""SELECT c.relname,a.attname,a.atttypid,a.atttypmod,a.attcollation,a.attnotnull
            FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped""",
                       [schema, list(CONTROL_PROCEDURE_COLUMNS)])
        actual_types = {(row[0], row[1]): row[2:] for row in cursor.fetchall() if (row[0], row[1]) in expected_types}
        checks['exact_dependency_column_types'] = actual_types == expected_types
        cursor.execute("""SELECT c.relname,has_table_privilege(%s,c.oid,'SELECT'),
            has_table_privilege(%s,c.oid,'INSERT'),has_table_privilege(%s,c.oid,'UPDATE'),
            has_table_privilege(%s,c.oid,'DELETE'),has_table_privilege(%s,c.oid,'TRUNCATE'),
            has_table_privilege(%s,c.oid,'TRIGGER'),has_table_privilege(%s,c.oid,'REFERENCES')
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind IN ('r','p','v','m','f') AND NOT
                (c.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))""", [control_role] * 7)
        checks['no_control_table_privileges'] = all(not any(row[1:]) for row in cursor.fetchall())
        cursor.execute("""SELECT n.nspname,c.relname,a.attname,
            has_column_privilege(%s,c.oid,a.attnum,'SELECT'),has_column_privilege(%s,c.oid,a.attnum,'INSERT'),
            has_column_privilege(%s,c.oid,a.attnum,'UPDATE'),has_column_privilege(%s,c.oid,a.attnum,'REFERENCES')
            FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE a.attnum>0 AND NOT a.attisdropped AND c.relkind IN ('r','p','v','m','f')
                AND NOT (c.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))""", [control_role] * 4)
        column_rows = cursor.fetchall()
        checks['exact_control_column_privileges'] = all(
            row[3:] == (
                row[0] == schema and row[2] in CONTROL_PROCEDURE_COLUMNS.get(row[1], ()),
                row[0] == schema and row[2] in CONTROL_INSERT_COLUMNS.get(row[1], ()),
                row[0] == schema and row[2] in CONTROL_UPDATE_COLUMNS.get(row[1], ()),
                False) for row in column_rows)
        checks['control_role_body_columns_denied'] = not any(
            row[0] == schema and row[1] == 'conversation_conversationrun'
            and row[2] in ('question', 'answer', 'citations', 'model_configuration')
            and row[3] for row in column_rows)
        # Ordinary runtime's machine-context reads need RLS; no global SELECT
        # revocation here, because the same login also serves human requests.
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a,
            LATERAL pg_catalog.aclexplode(a.attacl) acl
            WHERE acl.grantee=%s AND acl.is_grantable)""", [control_oid])
        checks['control_no_column_grant_options'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n,
            LATERAL pg_catalog.aclexplode(COALESCE(n.nspacl,pg_catalog.acldefault('n',n.nspowner))) acl
            WHERE acl.grantee=%s AND acl.is_grantable)""", [control_oid])
        checks['control_no_schema_grant_options'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class s,
            LATERAL pg_catalog.aclexplode(COALESCE(s.relacl,pg_catalog.acldefault('S',s.relowner))) acl
            WHERE s.relkind='S' AND acl.grantee=%s AND acl.is_grantable)""", [control_oid])
        checks['control_no_sequence_grant_options'] = cursor.fetchone()[0]
        cursor.execute("""SELECT s.oid,s.relowner,n.nspname,has_sequence_privilege(%s,s.oid,'USAGE'),
            has_sequence_privilege(%s,s.oid,'SELECT'),has_sequence_privilege(%s,s.oid,'UPDATE')
            FROM pg_catalog.pg_class s JOIN pg_catalog.pg_namespace n ON n.oid=s.relnamespace
            WHERE s.relkind='S' AND (has_sequence_privilege(%s,s.oid,'USAGE')
                OR has_sequence_privilege(%s,s.oid,'SELECT') OR has_sequence_privilege(%s,s.oid,'UPDATE'))""",
                       [control_role] * 6)
        sequences = cursor.fetchall()
        cursor.execute('SELECT pg_catalog.pg_get_serial_sequence(%s,%s)::regclass::oid',
                       [f'{_identifier(schema)}."conversation_streamevent"', 'id'])
        sequence_oid = cursor.fetchone()[0]
        checks['exact_event_sequence_usage'] = (
            len(sequences) == 1 and sequences[0] == (sequence_oid, owner_oid, schema, True, False, False))
        cursor.execute("""SELECT t.tgname,t.tgfoid,t.tgtype,t.tgenabled,t.tgnargs,t.tgargs,
            t.tgattr::text,t.tgqual,t.tgconstraint,t.tgdeferrable,t.tginitdeferred,t.tgoldtable,t.tgnewtable,t.tgparentid
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE NOT t.tgisinternal AND n.nspname=%s AND c.relname='conversation_conversationcontroltask'""",
                       [schema])
        triggers = cursor.fetchall()
        cursor.execute("SELECT p.oid FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace "
                       "WHERE n.nspname=%s AND p.proname='mra_conversation_write_guard' AND p.pronargs=0", [schema])
        guards = cursor.fetchall()
        guard_oid = guards[0][0] if len(guards) == 1 else 0
        checks['exact_task_trigger_binding'] = (
            len(triggers) == 1 and guard_oid != 0
            and triggers[0][:5] == ('mra_conversation_write_guard', guard_oid, 27, 'A', 0)
            and bytes(triggers[0][5]) == b''
            and triggers[0][6:] == ('', None, 0, False, False, None, None, 0))
        guard = conversation_write_function(schema=schema)
        cursor.execute("""SELECT p.prosrc,p.proowner,p.prosecdef,p.provolatile,p.proparallel,
            p.proleakproof,p.proisstrict,p.proconfig,p.prorettype,p.proargtypes::text,
            p.pronargs,p.pronargdefaults,p.prokind,p.proretset,l.lanname
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_language l ON l.oid=p.prolang WHERE p.oid=%s""",
                       [guard_oid])
        checks['exact_task_guard_function'] = cursor.fetchone() == (
            '\n'+guard['body']+'\n', owner_oid, False, 'v', 'u', False, False,
            ['search_path=pg_catalog, pg_temp'], 2279, '', 0, 0, 'f', False, 'plpgsql')
        receipt_guard = conversation_control_event_function(control_role=control_role, schema=schema)
        cursor.execute("""SELECT p.oid,p.prosrc,p.proowner,p.prosecdef,p.provolatile,p.proparallel,
            p.proleakproof,p.proisstrict,p.proconfig,p.prorettype,p.proargtypes::text,
            p.pronargs,p.pronargdefaults,p.prokind,p.proretset,l.lanname
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_language l ON l.oid=p.prolang
            WHERE n.nspname=%s AND p.proname='mra_conversation_control_event_guard'""", [schema])
        receipt_functions = cursor.fetchall()
        receipt_oid = receipt_functions[0][0] if len(receipt_functions) == 1 else 0
        checks['exact_receipt_insert_function'] = len(receipt_functions) == 1 and receipt_functions[0][1:] == (
            '\n'+receipt_guard['body']+'\n', owner_oid, False, 'v', 'u', False, False,
            ['search_path=pg_catalog, pg_temp'], 2279, '', 0, 0, 'f', False, 'plpgsql')
        cursor.execute("""SELECT t.tgtype,t.tgenabled,t.tgnargs,t.tgargs,t.tgattr::text,t.tgqual,
            t.tgconstraint,t.tgdeferrable,t.tginitdeferred,t.tgoldtable,t.tgnewtable,t.tgparentid
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE NOT t.tgisinternal AND n.nspname=%s AND c.relname='conversation_streamevent'
                AND t.tgname='mra_conversation_control_event_guard' AND t.tgfoid=%s""", [schema, receipt_oid])
        receipt_triggers = cursor.fetchall()
        checks['exact_receipt_insert_trigger'] = (
            receipt_oid != 0 and len(receipt_triggers) == 1
            and receipt_triggers[0][:3] == (7, 'A', 0) and bytes(receipt_triggers[0][3]) == b''
            and receipt_triggers[0][4:] == ('', None, 0, False, False, None, None, 0))
    return {'format_version': 1, 'checks': checks, 'passed': all(checks.values()),
            'verified_scope': 'control_function_column_acl_and_task_trigger_artifacts',
            'dependency_rls_verified': False, 'execution_verified': False, 'cleanup_verified': False,
            'installation_allowed': False, 'production_eligible': False}
