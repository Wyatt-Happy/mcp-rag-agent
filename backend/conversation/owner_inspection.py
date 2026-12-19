"""Read-only verification of the reviewed public-schema owner control pilot.

This does not verify human content policies, machine reconciliation, HTTP
wiring or retention cleanup and can never authorize production installation.
"""
import re

from django.db import connections
from django.db.migrations.loader import MigrationLoader

from operations.database_roles import DatabaseRoleError, _identifier

from .owner_cancel import OWNER_CANCEL_COLUMNS, OWNER_CANCEL_UPDATES, owner_cancel_function
from .owner_status import OWNER_STATUS_COLUMNS, owner_status_function
from .write_inspection import inspect_conversation_write_guard


def _owner_policy_rows(predicate_role, cancel_role):
    subject = "(NULLIF(current_setting('mra.owner_status_subject'::text, true), ''::text))::bigint"
    run = "(NULLIF(current_setting('mra.owner_status_run'::text, true), ''::text))::bigint"
    action = "(current_setting('mra.owner_control_action'::text, true) = 'cancel'::text)"
    predicates = {
        'auth_user': f'(id = {subject})',
        'identity_identitystate': f'(user_id = {subject})',
        'identity_managedlocalidentity': f'(user_id = {subject})',
        'conversation_conversation': f'(owner_id = {subject})',
        'conversation_conversationrun': f'((id = {run}) AND (EXISTS ( SELECT 1 '
            'FROM conversation_conversation c WHERE ((c.id = conversation_conversationrun.conversation_id) '
            f'AND (c.owner_id = {subject})))))',
    }
    rows = {(table, 'mra_owner_status_metadata', 'r', True, (predicate_role,), 'true', None)
            for table in OWNER_STATUS_COLUMNS}
    for table in OWNER_CANCEL_COLUMNS:
        expression = f'({action} AND {predicates[table]})'
        rows.add((table, 'mra_owner_cancel_metadata', 'r', True, (cancel_role,), expression, None))
        if table in OWNER_CANCEL_UPDATES:
            rows.add((table, 'mra_owner_cancel_update', 'w', True, (cancel_role,), expression, expression))
    event_check = (f'({action} AND (run_id = {run}) AND '
                   "((event_type)::text = 'cancelled'::text) AND (payload = jsonb_build_object('reason', 'user_cancelled')))" )
    rows.add(('conversation_streamevent', 'mra_owner_cancel_event', 'a', True, (cancel_role,), None, event_check))
    return rows


def inspect_owner_control(*, runtime_role, predicate_role, cancel_role, owner_role,
                          database_name, schema='public', using='default'):
    for value in (runtime_role, predicate_role, cancel_role, owner_role, database_name, schema):
        _identifier(value)
    if schema != 'public' or len({runtime_role, predicate_role, cancel_role, owner_role}) != 4:
        raise DatabaseRoleError('conversation_owner_inspection_binding_unsupported')
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DatabaseRoleError('conversation_owner_inspection_requires_postgresql')
    columns = {table: set(values) | set(OWNER_CANCEL_COLUMNS.get(table, ()))
               | set(OWNER_CANCEL_UPDATES.get(table, ())) for table, values in OWNER_STATUS_COLUMNS.items()}
    columns['conversation_streamevent'] = {'id', 'run_id', 'sequence', 'event_type', 'payload', 'created_at'}
    native = {'boolean': (16,-1,0), 'integer': (23,-1,0), 'bigint': (20,-1,0),
              'text': (25,-1,100), 'jsonb': (3802,-1,0), 'timestamp with time zone': (1184,-1,0)}
    expected_types = {}
    for model in MigrationLoader(None).project_state().apps.get_models():
        for field in model._meta.local_fields:
            if field.column not in columns.get(model._meta.db_table, ()):
                continue
            parameters = field.db_parameters(connection=connection)
            varchar = re.fullmatch(r'varchar\(([1-9][0-9]*)\)', parameters['type'] or '')
            signature = ((1043,int(varchar[1])+4,100) if varchar else native.get(parameters['type']))
            if signature is None or parameters.get('collation') is not None:
                raise DatabaseRoleError('conversation_owner_dependency_type_unsupported')
            expected_types[(model._meta.db_table,field.column)] = (*signature,not field.null)
    if set(expected_types) != {(table,column) for table,values in columns.items() for column in values}:
        raise DatabaseRoleError('conversation_owner_dependency_columns_unknown')
    checks = {'write_guard_artifacts': inspect_conversation_write_guard(
        runtime_role=runtime_role,owner_role=owner_role,database_name=database_name,using=using)['passed']}
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_user,session_user,current_database(),current_schemas(false)')
        checks['connection_binding'] = cursor.fetchone() == (runtime_role,runtime_role,database_name,['public'])
        cursor.execute('SELECT oid,rolname,rolcanlogin,rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,'
                       'rolreplication,rolinherit FROM pg_catalog.pg_roles WHERE rolname=ANY(%s)',
                       [[runtime_role,predicate_role,cancel_role,owner_role]])
        roles = {row[1]:row for row in cursor.fetchall()}
        if len(roles) != 4:
            raise DatabaseRoleError('conversation_owner_role_missing')
        protected_oids = [roles[name][0] for name in (runtime_role,predicate_role,cancel_role)]
        checks['limited_roles'] = (not any(roles[runtime_role][3:])
                                  and not any(roles[predicate_role][2:]) and not any(roles[cancel_role][2:]))
        cursor.execute('SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members '
                       'WHERE member=ANY(%s::oid[]) OR roleid=ANY(%s::oid[]))',
                       [protected_oids,[roles[predicate_role][0],roles[cancel_role][0]]])
        checks['no_role_membership'] = cursor.fetchone()[0]
        function_oids = {}
        for name,role,function in (
                ('mra_conversation_owner_status',predicate_role,owner_status_function(using=using)),
                ('mra_conversation_owner_cancel',cancel_role,owner_cancel_function())):
            cursor.execute("""SELECT p.oid,p.prosrc,p.proowner,l.lanname,p.provolatile,p.proparallel,
                p.proleakproof,p.prosecdef,p.proisstrict,p.proconfig,p.proargnames,p.prorettype,
                p.proargtypes::text,p.pronargs,p.pronargdefaults,p.prokind,p.proretset
                FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                JOIN pg_catalog.pg_language l ON l.oid=p.prolang WHERE n.nspname=%s AND p.proname=%s""",
                           [schema,name])
            functions = cursor.fetchall()
            function_oid = functions[0][0] if len(functions)==1 else 0
            function_oids[role] = function_oid
            checks[name+'_exact_source'] = len(functions)==1 and functions[0][1:] == (
                '\n'+function['body']+'\n',roles[role][0],'plpgsql','v','u',False,True,False,
                ['search_path=pg_catalog, pg_temp'],['mra_run'],3802,'20',1,0,'f',False)
            allowed = [roles[role][0],roles[runtime_role][0]]
            if role==predicate_role:
                allowed.append(roles[cancel_role][0])
            cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p,
                LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
                WHERE p.oid=%s AND (a.grantee<>ALL(%s::oid[]) OR a.privilege_type<>'EXECUTE' OR a.is_grantable))
                AND CASE WHEN %s=0 THEN false ELSE has_function_privilege(%s,%s,'EXECUTE') END""",
                           [function_oid,allowed,function_oid,runtime_role,function_oid])
            checks[name+'_exact_acl'] = cursor.fetchone()[0]
            if role==predicate_role:
                cursor.execute('SELECT CASE WHEN %s=0 THEN false '
                               "ELSE has_function_privilege(%s,%s,'EXECUTE') END",
                               [function_oid,cancel_role,function_oid])
                checks['cancel_can_call_fixed_status'] = cursor.fetchone()[0]
        cursor.execute("""SELECT c.relname,c.relkind,c.relowner,c.relrowsecurity,c.relforcerowsecurity
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s)""", [schema,list(columns)])
        tables = cursor.fetchall()
        checks['force_rls_tables'] = (len(tables)==len(columns) and all(
            row[1:]==('r',roles[owner_role][0],True,True) for row in tables))
        cursor.execute("""SELECT c.relname,a.attname,a.atttypid,a.atttypmod,a.attcollation,a.attnotnull
            FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped""", [schema,list(columns)])
        checks['native_dependency_columns'] = {
            (row[0],row[1]):row[2:] for row in cursor.fetchall() if (row[0],row[1]) in expected_types} == expected_types
        cursor.execute("""SELECT c.relname,p.polname,p.polcmd,p.polpermissive,
            ARRAY(SELECT r.rolname FROM pg_catalog.pg_roles r WHERE r.oid=ANY(p.polroles) ORDER BY r.rolname),
            pg_catalog.pg_get_expr(p.polqual,p.polrelid),pg_catalog.pg_get_expr(p.polwithcheck,p.polrelid)
            FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid=p.polrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s)""", [schema,list(columns)])
        policy_rows = {(row[0],row[1],row[2],row[3],tuple(row[4]),
                        ' '.join(row[5].split()) if row[5] else None,
                        ' '.join(row[6].split()) if row[6] else None) for row in cursor.fetchall()}
        checks['exact_policies'] = policy_rows == _owner_policy_rows(predicate_role,cancel_role)
        # Rejected even when a custom operator/function deparses similarly.
        cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d
            JOIN pg_catalog.pg_policy p ON d.classid='pg_catalog.pg_policy'::regclass AND d.objid=p.oid
            JOIN pg_catalog.pg_class c ON c.oid=p.polrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND d.refobjid>=16384
                AND d.refclassid IN ('pg_catalog.pg_proc'::regclass,'pg_catalog.pg_operator'::regclass,
                    'pg_catalog.pg_type'::regclass,'pg_catalog.pg_collation'::regclass))""", [schema,list(columns)])
        checks['native_policy_dependencies'] = cursor.fetchone()[0]
        for role in (predicate_role,cancel_role):
            cursor.execute("SELECT NOT has_parameter_privilege(%s,'session_replication_role','SET') "
                           "AND NOT has_parameter_privilege(%s,'session_replication_role','ALTER SYSTEM')", [role,role])
            checks[role+'_no_trigger_bypass'] = cursor.fetchone()[0]
            cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE c.relkind IN ('r','p','v','m','f')
                    AND NOT (c.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))
                    AND (has_table_privilege(%s,c.oid,'SELECT') OR has_table_privilege(%s,c.oid,'INSERT')
                        OR has_table_privilege(%s,c.oid,'UPDATE') OR has_table_privilege(%s,c.oid,'DELETE')
                        OR has_table_privilege(%s,c.oid,'TRUNCATE') OR has_table_privilege(%s,c.oid,'TRIGGER')
                        OR has_table_privilege(%s,c.oid,'REFERENCES')))
                AND has_schema_privilege(%s,%s,'USAGE')""", [role]*8+[schema])
            checks[role+'_no_table_privileges'] = cursor.fetchone()[0]
            allowed_functions = [function_oids[role]]
            if role==cancel_role:
                allowed_functions.append(function_oids[predicate_role])
            cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p
                WHERE p.oid>=16384 AND p.prosecdef AND p.oid<>ALL(%s::oid[])
                    AND has_function_privilege(%s,p.oid,'EXECUTE'))""", [allowed_functions,role])
            checks[role+'_no_other_definer'] = cursor.fetchone()[0]
            cursor.execute("""SELECT n.nspname,c.relname,a.attname,
                has_column_privilege(%s,c.oid,a.attnum,'SELECT'),has_column_privilege(%s,c.oid,a.attnum,'INSERT'),
                has_column_privilege(%s,c.oid,a.attnum,'UPDATE'),has_column_privilege(%s,c.oid,a.attnum,'REFERENCES')
                FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE a.attnum>0 AND NOT a.attisdropped AND c.relkind IN ('r','p','v','m','f')
                    AND NOT (c.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))""", [role]*4)
            acl_rows = cursor.fetchall()
            selects = OWNER_STATUS_COLUMNS if role==predicate_role else OWNER_CANCEL_COLUMNS
            checks[role+'_exact_columns'] = all(row[3:] == (
                row[0]==schema and row[2] in selects.get(row[1],()),
                role==cancel_role and row[0]==schema and row[1]=='conversation_streamevent'
                    and row[2] in ('run_id','sequence','event_type','payload','created_at'),
                role==cancel_role and row[0]==schema and row[2] in OWNER_CANCEL_UPDATES.get(row[1],()),
                False) for row in acl_rows)
            cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class WHERE relowner=%s)
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspowner=%s)
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_database WHERE datdba=%s)
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_type WHERE typowner=%s)
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc WHERE proowner=%s AND oid<>%s)
                AND NOT has_database_privilege(%s,current_database(),'CREATE')
                AND NOT has_database_privilege(%s,current_database(),'TEMP')
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE has_schema_privilege(%s,oid,'CREATE'))""",
                           [roles[role][0]]*5+[function_oids[role]]+[role]*3)
            checks[role+'_no_ddl'] = cursor.fetchone()[0]
            cursor.execute("""SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a,
                    LATERAL pg_catalog.aclexplode(a.attacl) x WHERE x.grantee=%s AND x.is_grantable)
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n,
                    LATERAL pg_catalog.aclexplode(n.nspacl) x WHERE x.grantee=%s AND x.is_grantable)
                AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c,
                    LATERAL pg_catalog.aclexplode(c.relacl) x WHERE x.grantee=%s AND x.is_grantable)""",
                           [roles[role][0]]*3)
            checks[role+'_no_grant_options'] = cursor.fetchone()[0]
            cursor.execute("""SELECT s.oid,s.relowner,has_sequence_privilege(%s,s.oid,'USAGE'),
                has_sequence_privilege(%s,s.oid,'SELECT'),has_sequence_privilege(%s,s.oid,'UPDATE')
                FROM pg_catalog.pg_class s WHERE s.relkind='S' AND (has_sequence_privilege(%s,s.oid,'USAGE')
                    OR has_sequence_privilege(%s,s.oid,'SELECT') OR has_sequence_privilege(%s,s.oid,'UPDATE'))""", [role]*6)
            sequences = cursor.fetchall()
            cursor.execute("SELECT pg_catalog.pg_get_serial_sequence('public.conversation_streamevent','id')::regclass::oid")
            sequence_oid = cursor.fetchone()[0]
            checks[role+'_exact_sequence'] = (sequences==[(sequence_oid,roles[owner_role][0],True,False,False)]
                                              if role==cancel_role else not sequences)
    return {'checks':checks,'passed':all(checks.values()), 'verified_scope':'public_owner_control_artifacts',
            'installation_allowed':False,'production_eligible':False,
            'content_rls_verified':False,'quota_reconciliation_verified':False,'cleanup_verified':False}
