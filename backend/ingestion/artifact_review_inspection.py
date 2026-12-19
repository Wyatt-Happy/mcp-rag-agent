"""Read-only catalog proof for the disabled finite quality decision extension."""
from django.conf import settings
from django.db import connections

from operations.database_roles import DatabaseRoleError, _identifier
from .artifact_review_policy import ARTIFACT_REVIEW_TABLE, artifact_review_plan


def artifact_review_configuration(*, using='default'):
    binding = getattr(settings, 'MCP_RAG_ARTIFACT_REVIEW_DATABASE_BINDING', None)
    if (using != 'default' or type(binding) is not dict or set(binding) != {
            'runtime_role', 'owner_role', 'database_name', 'review_role', 'execution_role'}):
        raise DatabaseRoleError('artifact_review_binding_invalid')
    for value in binding.values():
        _identifier(value)
    native = getattr(settings, 'MCP_RAG_NATIVE_TEXT_EXECUTION_DATABASE_BINDING', None)
    if (type(native) is not dict or any(binding[key] != native.get(key) for key in (
            'runtime_role', 'owner_role', 'database_name', 'execution_role'))
            or binding['review_role'] in native.values()
            or len({binding[key] for key in ('runtime_role', 'owner_role', 'review_role')}) != 3):
        raise DatabaseRoleError('artifact_review_parent_binding_invalid')
    return dict(binding)


def inspect_artifact_review(*, using='default'):
    binding = artifact_review_configuration(using=using)
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DatabaseRoleError('artifact_review_postgresql_required')
    plan = artifact_review_plan(**binding, using=using)
    role, runtime, owner, execution = (binding[key] for key in (
        'review_role', 'runtime_role', 'owner_role', 'execution_role'))
    checks = {}
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user,session_user,current_database(),"
            "pg_catalog.current_setting('server_version_num')::integer,current_schemas(false)")
        state = cursor.fetchone()
        checks['connection'] = (state is not None and state[:3] == (runtime, runtime, binding['database_name'])
            and 170000 <= state[3] < 180000 and state[4] == ['public'])
        cursor.execute('SELECT oid,rolname,rolcanlogin,rolsuper,rolbypassrls,rolcreatedb,'
            'rolcreaterole,rolreplication,rolinherit FROM pg_catalog.pg_roles WHERE rolname=ANY(%s)',
            [[role, runtime, owner, execution]])
        roles = {row[1]: row for row in cursor.fetchall()}
        checks['private_role'] = (set(roles) == {role, runtime, owner, execution}
            and all(value is False for value in roles[role][2:]))
        if not checks['connection'] or not checks['private_role']:
            return {'passed': False, 'checks': checks, 'binding': binding}
        role_oid, runtime_oid, owner_oid = (roles[name][0] for name in (role, runtime, owner))
        cursor.execute('SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members WHERE roleid=%s OR member=%s)',
            [role_oid, role_oid])
        checks['no_membership'] = cursor.fetchone()[0] is True
        cursor.execute("SELECT pg_catalog.has_schema_privilege(%s,'public','USAGE'),"
            "pg_catalog.has_schema_privilege(%s,'public','CREATE'),"
            "pg_catalog.has_database_privilege(%s,current_database(),'CREATE'),"
            "pg_catalog.has_database_privilege(%s,current_database(),'TEMPORARY')", [role] * 4)
        checks['no_creation'] = cursor.fetchone() == (True, False, False, False)
        columns = plan['columns']
        cursor.execute("""SELECT n.nspname,c.relname,c.relowner,c.relkind,c.relpersistence,
                c.relhasrules,c.relispartition,c.relrowsecurity,c.relforcerowsecurity
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relname=ANY(%s)""", [list(columns['select'])])
        tables = cursor.fetchall()
        checks['relations'] = ({row[1] for row in tables} == set(columns['select'])
            and all(row[2:7] == (owner_oid, 'r', 'p', False, False) for row in tables)
            and all(row[7:] == (True, True) for row in tables if row[1] in {
                ARTIFACT_REVIEW_TABLE, 'documents_document', 'documents_documentversion',
                'ingestion_parsetask', 'ingestion_parseartifact', 'ingestion_contentchunk'}))
        cursor.execute("""SELECT a.attname,a.atttypid,a.atttypmod,a.attnotnull,a.attgenerated,
                a.attidentity,a.atthasdef,a.attcollation
            FROM pg_catalog.pg_attribute a
            WHERE a.attrelid=pg_catalog.to_regclass(%s) AND a.attnum>0 AND NOT a.attisdropped
            ORDER BY a.attnum""", ['public.' + ARTIFACT_REVIEW_TABLE])
        event_columns = cursor.fetchall()
        checks['event_columns'] = (len(event_columns) == 4
            and [row[7] for row in event_columns] == [0, 0, 0, 100]
            and [row[:7] for row in event_columns] == [
                ('artifact_id', 20, -1, True, '', '', False),
                ('revision', 20, -1, True, '', '', False),
                ('payload', 3802, -1, True, '', '', False),
                ('sha256', 25, -1, True, '', '', False)])
        cursor.execute("""SELECT conname,contype,convalidated,condeferrable,condeferred,
                pg_catalog.pg_get_constraintdef(oid,false)
            FROM pg_catalog.pg_constraint WHERE conrelid=pg_catalog.to_regclass(%s)""",
            ['public.' + ARTIFACT_REVIEW_TABLE])
        constraints = cursor.fetchall()
        expected_constraints = {
            ('mra_artifact_review_pk', 'p', True, False, False, 'PRIMARY KEY (artifact_id, revision)'),
            ('mra_artifact_review_fk', 'f', True, False, False,
                'FOREIGN KEY (artifact_id) REFERENCES ingestion_parseartifact(id)'),
            ('mra_artifact_review_revision', 'c', True, False, False,
                'CHECK (((revision >= 1) AND (revision <= 1000)))'),
            ('mra_artifact_review_payload', 'c', True, False, False,
                "CHECK ((jsonb_typeof(payload) = 'object'::text))"),
            ('mra_artifact_review_hash', 'c', True, False, False,
                "CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text))"),
        }
        checks['event_constraints'] = len(constraints) == len(expected_constraints) and set(constraints) == expected_constraints
        cursor.execute("""SELECT n.nspname,c.relname,a.attname,
                pg_catalog.has_column_privilege(%s,c.oid,a.attnum,'SELECT'),
                pg_catalog.has_column_privilege(%s,c.oid,a.attnum,'UPDATE'),
                pg_catalog.has_column_privilege(%s,c.oid,a.attnum,'INSERT'),
                pg_catalog.has_column_privilege(%s,c.oid,a.attnum,'REFERENCES')
            FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE a.attnum>0 AND NOT a.attisdropped AND c.relkind IN ('r','p','v','m','f')
                AND NOT(c.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))""", [role] * 4)
        checks['effective_columns'] = all(row[3:] == tuple(
            row[0] == 'public' and row[2] in columns[privilege].get(row[1], ())
            for privilege in ('select', 'update', 'insert')) + (False,) for row in cursor.fetchall())
        cursor.execute("""SELECT n.nspname,c.relname,a.attname,g.privilege_type,g.grantee,g.grantor,g.is_grantable
            FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) g
            WHERE a.attnum>0 AND NOT a.attisdropped AND g.grantee=%s""", [role_oid])
        raw = cursor.fetchall()
        expected = {('public', table, name, privilege.upper(), role_oid, owner_oid, False)
            for privilege, selected in columns.items() for table, names in selected.items() for name in names}
        checks['raw_columns'] = len(raw) == len(expected) and set(raw) == expected
        privileges = ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'TRIGGER', 'REFERENCES', 'MAINTAIN')
        predicates = ' OR '.join("pg_catalog.has_table_privilege(%s,c.oid,'" + name + "')" for name in privileges)
        cursor.execute(f"""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind IN ('r','p','v','m','f')
                AND NOT(c.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))
                AND ({predicates}))""", [role] * len(privileges))
        checks['no_table_privileges'] = cursor.fetchone()[0] is True
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(c.relacl,pg_catalog.acldefault('r',c.relowner))) g
            WHERE c.relkind IN ('r','p','v','m','f') AND g.grantee IN (0,%s)
                AND NOT(c.oid<16384 AND n.nspname IN ('pg_catalog','information_schema')))""", [role_oid])
        checks['no_raw_table_grants'] = cursor.fetchone()[0] is True
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class s WHERE s.relkind='S'
            AND (pg_catalog.has_sequence_privilege(%s,s.oid,'USAGE')
                OR pg_catalog.has_sequence_privilege(%s,s.oid,'SELECT')
                OR pg_catalog.has_sequence_privilege(%s,s.oid,'UPDATE')))""", [role] * 3)
        checks['no_sequences'] = cursor.fetchone()[0] is True
        cursor.execute("""SELECT n.nspname,c.relname,p.polname,p.polcmd,p.polpermissive,p.polroles,
                pg_catalog.pg_get_expr(p.polqual,p.polrelid,false),
                pg_catalog.pg_get_expr(p.polwithcheck,p.polrelid,false)
            FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid=p.polrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE %s=ANY(p.polroles)""", [role_oid])
        policies = cursor.fetchall()
        expected_policies = {('public', table, name, command, True, (role_oid,), qual, check)
            for table, name, command, qual, check in plan['policies']}
        checks['policies'] = (len(policies) == len(expected_policies) and {
            (*row[:5], tuple(row[5]), *row[6:]) for row in policies} == expected_policies)
        from documents.deletion_worker_core import _inspect_core_function
        command_oid = _inspect_core_function(cursor, name=plan['command']['name'],
            body=plan['command']['body'], owner_oid=role_oid, executors=[runtime_oid],
            argument_names=['mra_actor', 'mra_identity', 'mra_factor', 'mra_task',
                'mra_approved', 'mra_notes', 'mra_expected', 'mra_deadline'],
            argument_types='20 20 20 20 16 25 25 1184', return_type=3802, definer=True,
            schema='public', checks=checks)
        guard_oid = _inspect_core_function(cursor, name=plan['guard']['name'], body=plan['guard']['body'],
            owner_oid=owner_oid, executors=[], argument_names=None, argument_types='', return_type=2279,
            definer=False, schema='public', checks=checks)
        matcher_oid = _inspect_core_function(cursor, name=plan['matcher']['name'], body=plan['matcher']['body'],
            owner_oid=role_oid, executors=[roles[execution][0]], argument_names=['mra_task'],
            argument_types='20', return_type=16, definer=True, schema='public', checks=checks)
        private_oids = [command_oid, matcher_oid]
        from .artifact_publication_inspection import inspect_artifact_publication_extension
        publication = inspect_artifact_publication_extension(cursor, plan, roles, checks)
        private_oids.extend(publication['private_oids'])
        cursor.execute("""SELECT p.oid FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE NOT(p.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))
                AND pg_catalog.has_function_privilege(%s,p.oid,'EXECUTE')""", [role])
        checks['effective_functions'] = {row[0] for row in cursor.fetchall()} == set(private_oids)
        cursor.execute("""SELECT p.oid,g.grantee,g.grantor,g.privilege_type,g.is_grantable
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,
                pg_catalog.acldefault('f',p.proowner))) g WHERE g.grantee=%s
                AND NOT(p.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))""", [role_oid])
        function_acl = cursor.fetchall()
        expected_function_acl = {(oid, role_oid, role_oid, 'EXECUTE', False) for oid in private_oids}
        checks['raw_function_acl'] = (len(function_acl) == len(expected_function_acl)
            and set(function_acl) == expected_function_acl)
        cursor.execute("""SELECT p.oid FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE p.proowner=%s AND NOT(n.nspname='public' AND p.oid=ANY(%s::oid[]))""",
            [role_oid, private_oids])
        checks['no_other_owned_functions'] = not cursor.fetchall()
        cursor.execute("""SELECT t.oid,t.tgname,t.tgfoid,t.tgtype,t.tgenabled,t.tgnargs,t.tgargs,
                t.tgqual,t.tgdeferrable,t.tginitdeferred,t.tgoldtable,t.tgnewtable
            FROM pg_catalog.pg_trigger t WHERE t.tgrelid=pg_catalog.to_regclass(%s) AND NOT t.tgisinternal""",
            ['public.' + ARTIFACT_REVIEW_TABLE])
        triggers = cursor.fetchall()
        checks['always_event_guards'] = (len(triggers) == 2 and {
            (row[1], row[2], row[3], row[4], row[5], bytes(row[6]), *row[7:]) for row in triggers} == {
                (name, guard_oid, kind, 'A', 0, b'', None, False, False, None, None)
                for name, kind in (('mra_artifact_review_event_row', 31),
                    ('mra_artifact_review_event_truncate', 34))})
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c
            WHERE c.relowner=%s AND c.oid>=16384)""", [role_oid])
        checks['no_owned_relations'] = cursor.fetchone()[0] is True
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_namespace WHERE nspowner=%s)
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_type WHERE typowner=%s)
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_database WHERE datdba=%s)
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_namespace
                WHERE pg_catalog.has_schema_privilege(%s,oid,'CREATE'))
            AND NOT pg_catalog.has_parameter_privilege(%s,'session_replication_role','SET')
            AND NOT pg_catalog.has_parameter_privilege(%s,'session_replication_role','ALTER SYSTEM')""",
            [role_oid] * 3 + [role] * 3)
        checks['no_ddl_or_trigger_bypass'] = cursor.fetchone()[0] is True
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped
                AND (pg_catalog.has_column_privilege(%s,c.oid,a.attnum,'INSERT')
                    OR pg_catalog.has_column_privilege(%s,c.oid,a.attnum,'UPDATE')))""",
            [['ingestion_parseartifact', ARTIFACT_REVIEW_TABLE], runtime, runtime])
        checks['runtime_cannot_mutate_decisions'] = cursor.fetchone()[0] is True
        checks['configuration_unchanged'] = artifact_review_configuration(using=using) == binding
    passed = bool(checks) and all(value is True for value in checks.values())
    commands = {'r': 'SELECT', 'a': 'INSERT', 'w': 'UPDATE'}
    return {'passed': passed, 'checks': checks, 'binding': binding,
        'role_oids': {role: role_oid} if passed else {},
        'policies': tuple({'table': table, 'name': name, 'command': commands[command],
            'role': role, 'using': qual, 'check': check}
            for table, name, command, qual, check in plan['policies']) if passed else (),
        'definer_oids': private_oids if passed else [],
        'runtime_function_oids': [command_oid, *publication['runtime_oids']] if passed else [],
        'matcher_oid': matcher_oid if passed else 0,
        'execution_function_oids': [matcher_oid, *publication['execution_oids']] if passed else [],
        'guard_oids': [*[row[0] for row in triggers], *publication['guard_oids']] if passed else [],
        'installed': False, 'production_eligible': False}


def verified_artifact_review_extension(*, runtime_role, owner_role, schema='public', using='default'):
    if getattr(settings, 'MCP_RAG_ARTIFACT_REVIEW_DATABASE_BINDING', None) is None:
        return {'passed': True, 'binding': None, 'checks': {}, 'role_oids': {}, 'policies': (),
            'definer_oids': [], 'runtime_function_oids': [], 'matcher_oid': 0,
            'execution_function_oids': [], 'guard_oids': []}
    binding = artifact_review_configuration(using=using)
    if schema != 'public' or binding['runtime_role'] != runtime_role or binding['owner_role'] != owner_role:
        raise DatabaseRoleError('artifact_review_parent_binding_invalid')
    result = inspect_artifact_review(using=using)
    if result['passed'] is not True:
        raise DatabaseRoleError('artifact_review_catalog_unverified')
    return result


def require_artifact_review(*, using='default'):
    if getattr(settings, 'MCP_RAG_ARTIFACT_REVIEW_ENABLED', False) is not True:
        raise DatabaseRoleError('artifact_review_disabled')
    # Keep the upstream gate. New source alone is not a substitute for the
    # complete native/source/whole catalog acceptance required by that gate.
    from ingestion.native_text_execution_inspection import require_native_text_execution
    require_native_text_execution()
    inspected = inspect_artifact_review(using=using)
    if inspected['passed'] is not True:
        raise DatabaseRoleError('artifact_review_catalog_unverified')
    return inspected['binding']
