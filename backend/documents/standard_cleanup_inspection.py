"""Read-only verification of the isolated standard-proof cleanup artifacts."""
import re
from importlib import import_module
from types import SimpleNamespace

from django.db import connections
from django.db.migrations.loader import MigrationLoader

from operations.database_roles import DatabaseRoleError, _identifier
from .standard_cleanup_policy import (
    STANDARD_CLEANUP_RECEIPT_COLUMNS, STANDARD_CLEANUP_TABLES,
    STANDARD_CLEANUP_UPDATE_COLUMNS, standard_cleanup_policies,
    standard_cleanup_scope_function, standard_cleanup_select_columns,
    standard_proof_cleanup_function, standard_proof_cleanup_lock_function,
)


def _cleanup_column_types(connection, models, columns):
    native = {'boolean': (16, -1, 0), 'smallint': (21, -1, 0), 'integer': (23, -1, 0),
              'bigint': (20, -1, 0), 'text': (25, -1, 100), 'jsonb': (3802, -1, 0),
              'timestamp with time zone': (1184, -1, 0)}
    result = {}
    for model in models:
        for field in model._meta.local_fields:
            if field.column not in columns.get(model._meta.db_table, ()):
                continue
            parameters = field.db_parameters(connection=connection)
            varchar = re.fullmatch(r'varchar\(([1-9][0-9]*)\)', parameters['type'] or '')
            signature = (1043, int(varchar[1]) + 4, 100) if varchar else native.get(parameters['type'])
            if signature is None or parameters.get('collation') is not None:
                raise DatabaseRoleError('standard_cleanup_dependency_type_unsupported')
            result[(model._meta.db_table, field.column)] = (*signature, not field.null)
    if set(result) != {(table, column) for table, names in columns.items() for column in names}:
        raise DatabaseRoleError('standard_cleanup_dependency_columns_unknown')
    return result


def _cleanup_guard_source():
    statements = []
    collector = SimpleNamespace(connection=SimpleNamespace(vendor='postgresql'),
                                execute=lambda statement, params=None: statements.append(statement))
    import_module('documents.migrations.0017_standard_proof_retirement').install_standard_asset_guard(None, collector)
    parts = statements[0].split('$asset$')
    if len(parts) != 3:
        raise DatabaseRoleError('standard_cleanup_guard_source_invalid')
    return parts[1]


def _cleanup_policy_expression(value, schema):
    if value is None:
        return None
    for prefix in (_identifier(schema) + '.', schema + '.'):
        value = value.replace(prefix + 'mra_', 'mra_')
    return value


def _cleanup_constraints(cursor, models, schema):
    """Verify native keys, fixed checks and partial unique proof bindings."""
    expected_checks = {}
    expected_keys = {}
    expected_foreign = {}
    expected_unique = {}
    for model in models:
        table = model._meta.db_table
        if table not in STANDARD_CLEANUP_TABLES:
            continue
        expected_keys[(table, table + '_pkey')] = ('p', ('id',))
        for field in model._meta.local_fields:
            if field.get_internal_type() in {'PositiveIntegerField', 'PositiveBigIntegerField'}:
                expression = f'({field.column} >= 0)'
                expected_checks[(table, '@implicit:' + expression)] = expression
            if field.is_relation:
                expected_foreign[(table, field.column)] = (
                    field.target_field.model._meta.db_table, field.target_field.column)
        for constraint in model._meta.constraints:
            if hasattr(constraint, 'fields'):
                names = tuple(model._meta.get_field(name).column for name in constraint.fields)
                expected_unique[(table, constraint.name)] = names
    status = "((status)::text = ANY ((ARRAY['pending'::character varying, 'approved'::character varying, 'rejected'::character varying, 'revoked'::character varying])::text[]))"
    for table, prefix in (('documents_standardgovernancerevision', 'standard_governance'),
                          ('documents_projectstandardadoption', 'standard_adoption')):
        expected_checks[(table, prefix + '_status_known')] = status
        if prefix == 'standard_governance':
            expected_checks[(table, prefix + '_revisions_positive')] = '((expected_source_revision >= 1) AND (record_revision >= 1))'
        else:
            expected_checks[(table, prefix + '_revision_positive')] = '(record_revision >= 1)'
        expected_checks[(table, prefix + '_independent_decider')] = '((decided_by_id IS NULL) OR (NOT ((decided_by_id = requested_by_id) AND (decided_by_id IS NOT NULL))))'
    expected_checks[('documents_projectstandardadoption', 'standard_adoption_half_open_range')] = '(valid_to > valid_from)'
    expected_checks[('documents_standardproofretirement', 'standard_retirement_result_known')] = (
        "((deletion_revision >= 1) AND ((manifest_encoding)::text = 'pg-jsonb-utf8-v1'::text) AND ((result)::text = 'retired'::text))")
    # These PostgreSQL deparser forms belong to the fixed 0016 schema. Values
    # remain literal tokens; only formatting whitespace is insignificant.
    source_kinds = "((kind)::text = ANY ((ARRAY['approved_snapshot'::character varying, 'proposed_standard'::character varying, 'cleanup_source_snapshot'::character varying, 'cleanup_proposed_standard'::character varying, 'cleanup_approved_snapshot'::character varying])::text[]))"
    adoption_kinds = "((kind)::text = ANY ((ARRAY['adoption_scope'::character varying, 'project_snapshot'::character varying, 'cleanup_adoption_scope'::character varying])::text[]))"
    ordinary_kinds = "((kind)::text = ANY ((ARRAY['approved_snapshot'::character varying, 'proposed_standard'::character varying, 'adoption_scope'::character varying, 'project_snapshot'::character varying])::text[]))"
    cleanup_kinds = "((kind)::text = ANY ((ARRAY['cleanup_source_snapshot'::character varying, 'cleanup_proposed_standard'::character varying, 'cleanup_approved_snapshot'::character varying, 'cleanup_adoption_scope'::character varying])::text[]))"
    ordinary_origins = "((origin)::text = ANY ((ARRAY['approval'::character varying, 'reconstructed'::character varying])::text[]))"
    all_origins = "((origin)::text = ANY ((ARRAY['approval'::character varying, 'reconstructed'::character varying, 'retirement_reconstructed'::character varying])::text[]))"
    proof = 'documents_standardproofprojection'
    expected_checks[(proof, 'standard_proof_source_kind')] = (
        f'(((adoption_id IS NULL) AND {source_kinds} AND (standard_revision_id IS NOT NULL)) OR '
        f'((adoption_id IS NOT NULL) AND {adoption_kinds} AND (standard_revision_id IS NULL)))')
    expected_checks[(proof, 'standard_proof_encoding_known')] = (
        f"(((encoding)::text = 'python-json-utf8-v1'::text) AND {all_origins} AND (record_revision >= 1) AND (schema_version = 1))")
    expected_checks[(proof, 'standard_proof_use_binding')] = (
        f'(((deletion_id IS NULL) AND (deletion_revision IS NULL) AND {ordinary_kinds} AND {ordinary_origins}) OR '
        f"((deletion_id IS NOT NULL) AND (deletion_revision >= 1) AND (deletion_revision IS NOT NULL) AND {cleanup_kinds} AND ((origin)::text = 'retirement_reconstructed'::text)))")
    cursor.execute("""SELECT c.relname,k.conname,k.contype,
        ARRAY(SELECT a.attname FROM pg_catalog.unnest(k.conkey) WITH ORDINALITY AS keys(num,pos)
            JOIN pg_catalog.pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=keys.num ORDER BY keys.pos),
        pg_catalog.pg_get_expr(k.conbin,k.conrelid),k.convalidated,k.condeferrable,k.condeferred,
        dest.relname,ARRAY(SELECT a.attname FROM pg_catalog.unnest(k.confkey) WITH ORDINALITY AS keys(num,pos)
            JOIN pg_catalog.pg_attribute a ON a.attrelid=k.confrelid AND a.attnum=keys.num ORDER BY keys.pos),
        k.confdeltype,k.confupdtype,dest.relnamespace=c.relnamespace
        FROM pg_catalog.pg_constraint k JOIN pg_catalog.pg_class c ON c.oid=k.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_catalog.pg_class dest ON dest.oid=k.confrelid
        WHERE n.nspname=%s AND c.relname=ANY(%s)""", [schema, list(STANDARD_CLEANUP_TABLES)])
    rows = cursor.fetchall()
    checks = {(row[0], row[1] if (row[0], row[1]) in expected_checks else '@implicit:' + row[4]): row[4]
              for row in rows if row[2] == 'c' and row[5] and not row[6] and not row[7]}
    keys = {(row[0], row[1]): (row[2], tuple(row[3])) for row in rows if row[2] == 'p' and row[5] and not row[6]}
    foreign = {(row[0], row[3][0]): (row[8], row[9][0]) for row in rows if row[2] == 'f'
               and row[5] and row[10:12] == ('a', 'a') and row[12]
               and len(row[3]) == len(row[9]) == 1 and row[6] and row[7]}
    cursor.execute("""SELECT c.relname,i.relname,x.indisunique,x.indisvalid,x.indisready,x.indimmediate,
        ARRAY(SELECT a.attname FROM pg_catalog.unnest(x.indkey) WITH ORDINALITY AS keys(num,pos)
            JOIN pg_catalog.pg_attribute a ON a.attrelid=x.indrelid AND a.attnum=keys.num ORDER BY keys.pos),
        pg_catalog.pg_get_expr(x.indpred,x.indrelid),x.indexprs IS NULL
        FROM pg_catalog.pg_index x JOIN pg_catalog.pg_class c ON c.oid=x.indrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_class i ON i.oid=x.indexrelid
        WHERE n.nspname=%s AND c.relname=ANY(%s) AND x.indisunique AND NOT x.indisprimary""", [schema, list(STANDARD_CLEANUP_TABLES)])
    predicates = {
        'standard_proof_revision_unique': f'({ordinary_origins} AND (standard_revision_id IS NOT NULL))',
        'standard_proof_adoption_unique': f'((adoption_id IS NOT NULL) AND {ordinary_origins})',
        'standard_cleanup_revision_unique': "(((origin)::text = 'retirement_reconstructed'::text) AND (standard_revision_id IS NOT NULL))",
        'standard_cleanup_adoption_unique': "((adoption_id IS NOT NULL) AND ((origin)::text = 'retirement_reconstructed'::text))",
    }
    uniques = {(row[0], row[1]): tuple(row[6]) for row in cursor.fetchall()
               if all(row[2:6]) and row[8] and row[7] == predicates.get(row[1])}
    return (checks == expected_checks and keys == expected_keys and foreign == expected_foreign and uniques == expected_unique
            and sum(row[2] == 'f' for row in rows) == len(expected_foreign)
            and sum(row[2] == 'c' for row in rows) == len(expected_checks)
            and all(row[2] in {'p', 'f', 'c', 'u'} for row in rows))


def inspect_standard_proof_cleanup(*, runtime_role, cleanup_role, owner_role, database_name,
                                   schema='public', using='default'):
    from .deletion_approval_artifacts import deletion_approval_artifact_contract
    from .deletion_approval_inspection import inspect_deletion_approval_additions
    for value in (runtime_role, cleanup_role, owner_role, database_name, schema):
        _identifier(value)
    if len({runtime_role, cleanup_role, owner_role}) != 3:
        raise DatabaseRoleError('standard_cleanup_roles_must_be_separate')
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DatabaseRoleError('standard_cleanup_requires_postgresql')
    models = list(MigrationLoader(None).project_state().apps.get_models(include_auto_created=True))
    additions = deletion_approval_artifact_contract(runtime_role=runtime_role, cleanup_role=cleanup_role,
        owner_role=owner_role, schema=schema, using=using)
    additions = {**additions, 'role_names': {'runtime': runtime_role, 'cleanup': cleanup_role, 'owner': owner_role}}
    protected = tuple(dict.fromkeys((*STANDARD_CLEANUP_TABLES, *additions['protected_tables'])))
    selects = standard_cleanup_select_columns()
    for table, names in additions['select_columns'].items():
        selects[table] = tuple(dict.fromkeys((*selects.get(table, ()), *names)))
    updates = {table: tuple(dict.fromkeys((*names, *additions['update_columns'].get(table, ()))))
        for table, names in STANDARD_CLEANUP_UPDATE_COLUMNS.items()}
    updates.update({table: names for table, names in additions['update_columns'].items() if table not in updates})
    columns = {table: set(names) | set(updates.get(table, ())) for table, names in selects.items()}
    for model in models:
        if model._meta.db_table in protected:
            columns[model._meta.db_table] = {field.column for field in model._meta.local_fields}
    expected_types = _cleanup_column_types(connection, models, columns)
    retire = standard_proof_cleanup_function(schema=schema, using=using)
    lock_function = standard_proof_cleanup_lock_function(schema=schema, using=using)
    scope = standard_cleanup_scope_function(cleanup_role=cleanup_role, schema=schema, using=using)
    checks = {}
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_user,session_user,current_database(),current_schemas(false)')
        checks['connection_binding'] = cursor.fetchone() == (runtime_role, runtime_role, database_name, [schema])
        cursor.execute('SELECT oid,rolname,rolcanlogin,rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,rolreplication,rolinherit '
                       'FROM pg_catalog.pg_roles WHERE rolname=ANY(%s)', [[runtime_role, cleanup_role, owner_role]])
        roles = {row[1]: row for row in cursor.fetchall()}
        if len(roles) != 3:
            raise DatabaseRoleError('standard_cleanup_roles_missing')
        runtime_oid, cleanup_oid, owner_oid = (roles[name][0] for name in (runtime_role, cleanup_role, owner_role))
        checks['limited_roles'] = roles[runtime_role][2] and not any(roles[runtime_role][3:]) and not any(roles[cleanup_role][2:])
        cursor.execute('SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members '
                       'WHERE member=ANY(%s::oid[]) OR roleid=%s)', [[runtime_oid, cleanup_oid], cleanup_oid])
        checks['no_role_membership'] = cursor.fetchone()[0]
        function_oids = {}
        for name, expected, role_oid, definer, rettype, argtypes, argnames, configs in (
                ('mra_standard_proof_retire', retire, cleanup_oid, True, 20, '20 20',
                 ['mra_deletion', 'mra_revision'], ['search_path=pg_catalog, pg_temp', 'TimeZone=utc']),
                ('mra_standard_proof_lock_scope', lock_function, cleanup_oid, True, 20, '20 20',
                 ['mra_deletion', 'mra_revision'], ['search_path=pg_catalog, pg_temp', 'TimeZone=utc']),
                ('mra_standard_cleanup_scope', scope, owner_oid, False, 16, '25 20 20 20',
                 ['mra_kind', 'mra_first', 'mra_second', 'mra_third'], ['search_path=pg_catalog, pg_temp'])):
            cursor.execute("""SELECT p.oid,p.prosrc,p.proowner,l.lanname,p.provolatile,p.proparallel,p.proleakproof,
                p.prosecdef,p.proisstrict,p.proconfig,p.proargnames,p.prorettype,p.proargtypes::text,
                p.pronargs,p.pronargdefaults,p.prokind,p.proretset,p.proallargtypes,p.proargmodes,
                p.provariadic,p.prosupport::oid,p.protrftypes
                FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                JOIN pg_catalog.pg_language l ON l.oid=p.prolang WHERE n.nspname=%s AND p.proname=%s""", [schema, name])
            functions = cursor.fetchall()
            oid = functions[0][0] if len(functions) == 1 else 0
            function_oids[name] = oid
            checks[name + '_exact_source'] = len(functions) == 1 and functions[0][1:] == (
                '\n' + expected['body'] + '\n', role_oid, 'plpgsql', 'v', 'u', False, definer, False,
                configs, argnames, rettype, argtypes, len(argnames), 0, 'f', False, None, None, 0, 0, None)
            allowed = [cleanup_oid, runtime_oid] if definer else [owner_oid, cleanup_oid, runtime_oid]
            cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_proc p,
                LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
                WHERE p.oid=%s AND (a.grantee<>ALL(%s::oid[]) OR a.privilege_type<>'EXECUTE' OR a.is_grantable))
                AND CASE WHEN %s=0 THEN false ELSE has_function_privilege(%s,%s,'EXECUTE') END""",
                           [oid, allowed, oid, runtime_role, oid])
            checks[name + '_exact_acl'] = cursor.fetchone()[0]
        additions_result = inspect_deletion_approval_additions(cursor, additions, roles, schema)
        checks.update(additions_result['checks'])
        function_oids.update(additions_result['function_oids'])
        cleanup_functions = [function_oids['mra_standard_proof_retire'], function_oids['mra_standard_proof_lock_scope'],
            *[function_oids[name] for name, spec in {**additions['functions'],
                **additions['guard_specs']['functions']}.items() if spec['owner_kind'] == 'cleanup']]
        cursor.execute('SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_proc WHERE prosecdef AND oid<>ALL(%s::oid[]))',
                       [[function_oids['mra_standard_proof_retire'], function_oids['mra_standard_proof_lock_scope'],
                         *additions_result['definer_oids']]])
        checks['no_other_definers'] = cursor.fetchone()[0]
        cursor.execute('SELECT has_schema_privilege(%s,%s,%s) AND has_schema_privilege(%s,%s,%s) '
                       'AND has_function_privilege(%s,%s,%s)',
                       [runtime_role, schema, 'USAGE', cleanup_role, schema, 'USAGE', cleanup_role,
                        function_oids['mra_standard_cleanup_scope'], 'EXECUTE'])
        checks['scope_executable_by_both_roles'] = cursor.fetchone()[0]
        cursor.execute("""SELECT c.oid,c.relname,c.relkind,c.relowner,c.relrowsecurity,c.relforcerowsecurity
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s)""", [schema, list(columns)])
        relations = cursor.fetchall()
        checks['exact_base_dependencies'] = ({row[1] for row in relations} == set(columns)
            and all(row[2] == 'r' and row[3] == owner_oid and (row[4] and row[5] if row[1] in protected
                else not row[4] and not row[5]) for row in relations))
        cursor.execute("""SELECT c.relname,a.attname,a.atttypid,a.atttypmod,a.attcollation,a.attnotnull
            FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relname=ANY(%s)
                AND a.attnum>0 AND NOT a.attisdropped""", [schema, list(columns)])
        actual_columns = cursor.fetchall()
        checks['exact_column_types'] = ({(row[0], row[1]): row[2:] for row in actual_columns
            if (row[0], row[1]) in expected_types} == expected_types
            and {(row[0], row[1]) for row in actual_columns if row[0] in protected}
                == {key for key in expected_types if key[0] in protected})
        checks['exact_constraints'] = _cleanup_constraints(cursor, models, schema)
        cursor.execute("""SELECT c.relname,p.polname,p.polcmd,p.polpermissive,p.polroles,
            pg_catalog.pg_get_expr(p.polqual,p.polrelid),pg_catalog.pg_get_expr(p.polwithcheck,p.polrelid)
            FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid=p.polrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relname=ANY(%s)""",
                       [schema, list(protected)])
        actual_policies = {(row[0], row[1], row[2], row[3], tuple(row[4]),
            _cleanup_policy_expression(row[5], schema), _cleanup_policy_expression(row[6], schema)) for row in cursor.fetchall()}
        commands = {'SELECT': 'r', 'UPDATE': 'w', 'INSERT': 'a'}
        policies = [*standard_cleanup_policies(runtime_role=runtime_role, cleanup_role=cleanup_role, schema=schema, using=using),
                    *additions['policies']]
        expected_policies = {(item['table'], item['name'], commands[item['command']], True,
            (roles[item['role']][0],), _cleanup_policy_expression(item['using'], schema),
            _cleanup_policy_expression(item['check'], schema)) for item in policies}
        checks['exact_policies'] = actual_policies == expected_policies
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_depend d
            JOIN pg_catalog.pg_policy p ON d.classid='pg_catalog.pg_policy'::regclass AND d.objid=p.oid
            JOIN pg_catalog.pg_class c ON c.oid=p.polrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND d.refobjid>=16384
                AND d.refclassid IN ('pg_catalog.pg_proc'::regclass,'pg_catalog.pg_operator'::regclass,
                    'pg_catalog.pg_type'::regclass,'pg_catalog.pg_collation'::regclass)
                AND NOT (d.refclassid='pg_catalog.pg_proc'::regclass AND d.refobjid=ANY(%s::oid[])))""",
                       [schema, list(protected), [function_oids['mra_standard_cleanup_scope'],
                                                *additions_result['scope_function_oids']]])
        checks['native_policy_dependencies'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='pg_catalog' AND p.oid>=16384)
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_operator o JOIN pg_catalog.pg_namespace n ON n.oid=o.oprnamespace
                WHERE n.nspname='pg_catalog' AND (o.oid>=16384 OR o.oprcode::oid>=16384))
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid=t.typnamespace
                WHERE n.nspname='pg_catalog' AND t.oid>=16384)
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_cast WHERE oid>=16384
                AND (castsource=ANY(%s::oid[]) OR casttarget=ANY(%s::oid[])))""",
                       [[16, 20, 21, 23, 25, 1043, 1184, 3802]] * 2)
        checks['native_resolution'] = cursor.fetchone()[0]
        guard_source = _cleanup_guard_source()
        cursor.execute("""SELECT t.oid,c.relname,t.tgname,p.prosrc,
            t.tgtype=31 AND t.tgenabled='A' AND t.tgnargs=0 AND t.tgargs=''::bytea AND t.tgattr=''::int2vector
            AND t.tgqual IS NULL AND t.tgconstraint=0 AND t.tgconstrrelid=0 AND t.tgparentid=0
            AND NOT t.tgdeferrable AND NOT t.tginitdeferred AND p.proowner=%s AND n.oid=fn.oid
            AND p.proname='mra_standard_asset_guard' AND p.prokind='f' AND p.prorettype=2279
            AND p.pronargs=0 AND p.pronargdefaults=0 AND p.proargtypes=''::oidvector
            AND p.proallargtypes IS NULL AND p.proargmodes IS NULL AND p.proargnames IS NULL
            AND p.provariadic=0 AND p.prosupport=0 AND p.protrftypes IS NULL
            AND p.prolang=(SELECT oid FROM pg_catalog.pg_language WHERE lanname='plpgsql')
            AND NOT p.prosecdef AND NOT p.proisstrict AND NOT p.proleakproof AND p.provolatile='v' AND p.proparallel='u'
            AND p.proconfig=ARRAY['search_path=pg_catalog, pg_temp']::text[]
            AND p.proacl IS NOT NULL AND (SELECT count(*)=1 AND bool_and(a.grantee=p.proowner AND a.grantor=p.proowner
                AND a.privilege_type='EXECUTE' AND NOT a.is_grantable) FROM pg_catalog.aclexplode(p.proacl) a)
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_namespace fn ON fn.oid=p.pronamespace
            WHERE NOT t.tgisinternal AND n.nspname=%s AND c.relname=ANY(%s)""",
                       [owner_oid, schema, list(STANDARD_CLEANUP_TABLES)])
        guards = cursor.fetchall()
        checks['exact_asset_guards'] = len(guards) == 4 and {row[1] for row in guards} == set(STANDARD_CLEANUP_TABLES) and all(
            row[2] == 'mra_standard_asset_guard' and row[3] == guard_source and row[4] for row in guards)
        allowed_guards = [row[0] for row in guards]
        # Retention history is an existing dependency with its own exact guard.
        from operations.database_roles import _standard_guard_oids
        cursor.execute("""SELECT c.oid FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s)""", [schema, ['documents_standardproofprojection',
                'documents_standardproofretirement', 'documents_standardproofretentionevent']])
        protected = [row[0] for row in cursor.fetchall()]
        historical_guards, valid = _standard_guard_oids(cursor, schema=schema, owner_oid=owner_oid, protected_oids=protected)
        checks['retention_and_receipt_guards'] = valid
        allowed_guards.extend(historical_guards)
        allowed_guards.extend(additions_result['guard_oids'])
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_trigger WHERE NOT tgisinternal
            AND tgrelid=ANY(%s::oid[]) AND oid<>ALL(%s::oid[]))
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_rewrite WHERE rulename<>'_RETURN' AND ev_class=ANY(%s::oid[]))""",
                       [[row[0] for row in relations], allowed_guards, [row[0] for row in relations]])
        checks['no_unknown_dependency_hooks'] = cursor.fetchone()[0]
        for role in (runtime_role, cleanup_role):
            cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class WHERE relowner=%s)
                AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_namespace WHERE nspowner=%s)
                AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_database WHERE datdba=%s)
                AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_type WHERE typowner=%s)
                AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_proc WHERE proowner=%s AND oid<>ALL(%s::oid[]))
                AND NOT has_database_privilege(%s,current_database(),'CREATE') AND NOT has_database_privilege(%s,current_database(),'TEMP')
                AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_namespace WHERE has_schema_privilege(%s,oid,'CREATE'))
                AND NOT has_parameter_privilege(%s,'session_replication_role','SET')
                AND NOT has_parameter_privilege(%s,'session_replication_role','ALTER SYSTEM')""",
                [roles[role][0]] * 5 + [cleanup_functions
                    if role == cleanup_role else []] + [role] * 5)
            checks[role + '_no_ddl_or_trigger_bypass'] = cursor.fetchone()[0]
        cursor.execute("""SELECT n.nspname,c.relname,a.attname,
            has_column_privilege(%s,c.oid,a.attnum,'SELECT'),has_column_privilege(%s,c.oid,a.attnum,'INSERT'),
            has_column_privilege(%s,c.oid,a.attnum,'UPDATE'),has_column_privilege(%s,c.oid,a.attnum,'REFERENCES'),a.attgenerated
            FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE a.attnum>0 AND NOT a.attisdropped
            AND c.relkind IN ('r','p','v','m','f') AND NOT(c.oid<16384 AND n.nspname IN ('pg_catalog','information_schema'))""", [cleanup_role] * 4)
        acl = cursor.fetchall()
        checks['cleanup_exact_columns'] = all(row[3:] == (
            row[0] == schema and row[2] in selects.get(row[1], ()),
            row[0] == schema and row[1] == 'documents_standardproofretirement' and row[2] in STANDARD_CLEANUP_RECEIPT_COLUMNS,
            row[0] == schema and row[2] in updates.get(row[1], ()), False, '') for row in acl)
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c WHERE c.relkind IN ('r','p','v','m','f')
            AND NOT(c.oid<16384 AND c.relnamespace IN ('pg_catalog'::regnamespace,'information_schema'::regnamespace))
            AND (has_table_privilege(%s,c.oid,'SELECT') OR has_table_privilege(%s,c.oid,'INSERT')
                OR has_table_privilege(%s,c.oid,'UPDATE') OR has_table_privilege(%s,c.oid,'DELETE')
                OR has_table_privilege(%s,c.oid,'TRUNCATE') OR has_table_privilege(%s,c.oid,'TRIGGER')
                OR has_table_privilege(%s,c.oid,'REFERENCES')))""", [cleanup_role] * 7)
        checks['cleanup_no_table_grants'] = cursor.fetchone()[0]
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_attribute a,LATERAL pg_catalog.aclexplode(a.attacl) x
                WHERE x.grantee=%s AND x.is_grantable)
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c,LATERAL pg_catalog.aclexplode(c.relacl) x WHERE x.grantee=%s AND x.is_grantable)
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_namespace n,LATERAL pg_catalog.aclexplode(n.nspacl) x WHERE x.grantee=%s AND x.is_grantable)
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_database d,LATERAL pg_catalog.aclexplode(d.datacl) x WHERE x.grantee=%s AND x.is_grantable)""", [cleanup_oid] * 4)
        checks['cleanup_no_grant_options'] = cursor.fetchone()[0]
        cursor.execute("""SELECT c.oid,c.relowner,has_sequence_privilege(%s,c.oid,'USAGE'),
            has_sequence_privilege(%s,c.oid,'SELECT'),has_sequence_privilege(%s,c.oid,'UPDATE') FROM pg_catalog.pg_class c
            WHERE c.relkind='S' AND (has_sequence_privilege(%s,c.oid,'USAGE') OR has_sequence_privilege(%s,c.oid,'SELECT')
                OR has_sequence_privilege(%s,c.oid,'UPDATE'))""", [cleanup_role] * 6)
        sequences = cursor.fetchall()
        cursor.execute('SELECT pg_catalog.pg_get_serial_sequence(%s,%s)::regclass::oid',
                       [_identifier(schema) + '.documents_standardproofretirement', 'id'])
        sequence_oid = cursor.fetchone()[0]
        checks['cleanup_exact_sequence'] = sequences == [(sequence_oid, owner_oid, True, False, False)]
        cursor.execute("""SELECT a.attnotnull AND a.atttypid=20 AND s.seqtypid=20
            AND EXISTS(SELECT 1 FROM pg_catalog.pg_depend x WHERE x.classid='pg_catalog.pg_class'::regclass
                AND x.objid=%s AND x.refclassid='pg_catalog.pg_class'::regclass AND x.refobjid=c.oid
                AND x.refobjsubid=a.attnum AND x.deptype IN ('a','i'))
            AND ((a.attidentity IN ('a','d') AND d.oid IS NULL) OR (a.attidentity=''
                AND pg_catalog.pg_get_expr(d.adbin,d.adrelid)=pg_catalog.format('nextval(%%L::regclass)',%s::regclass::text)))
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid AND a.attname='id' AND NOT a.attisdropped
            LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
            LEFT JOIN pg_catalog.pg_sequence s ON s.seqrelid=%s
            WHERE n.nspname=%s AND c.relname='documents_standardproofretirement'""",
                       [sequence_oid, sequence_oid, sequence_oid, schema])
        binding = cursor.fetchall()
        checks['receipt_native_sequence_binding'] = binding == [(True,)]
        cursor.execute("""SELECT c.relname,a.attname,has_column_privilege(%s,c.oid,a.attnum,'UPDATE'),
            has_column_privilege(%s,c.oid,a.attnum,'INSERT'),has_column_privilege(%s,c.oid,a.attnum,'SELECT'),
            has_column_privilege(%s,c.oid,a.attnum,'REFERENCES') FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid=a.attrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped""",
            [runtime_role] * 4 + [schema, list(STANDARD_CLEANUP_TABLES)])
        metadata = {'id', 'deletion_id', 'deletion_revision', 'version_id', 'actor_id', 'retired_at', 'result'}
        checks['runtime_cannot_erase_or_read_manifest'] = all(row[2] == (row[0] in STANDARD_CLEANUP_TABLES[:2] and row[1] == 'id')
            and (row[0] != 'documents_standardproofretirement' or not row[3] and row[4] == (row[1] in metadata))
            and not row[5] for row in cursor.fetchall())
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND (has_table_privilege(%s,c.oid,'DELETE')
                OR has_table_privilege(%s,c.oid,'TRUNCATE') OR has_table_privilege(%s,c.oid,'TRIGGER')))""",
                       [schema, list(STANDARD_CLEANUP_TABLES)] + [runtime_role] * 3)
        checks['runtime_cannot_remove_history'] = cursor.fetchone()[0]
        cursor.execute("""SELECT c.relname,a.attname,has_column_privilege(%s,c.oid,a.attnum,'SELECT'),
            has_column_privilege(%s,c.oid,a.attnum,'INSERT'),has_column_privilege(%s,c.oid,a.attnum,'UPDATE'),
            has_column_privilege(%s,c.oid,a.attnum,'REFERENCES'),a.attgenerated
            FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped""",
            [runtime_role] * 4 + [schema, list(additions['protected_tables'])])
        checks['approval_runtime_exact_columns'] = all(row[2:] == (
            row[1] in additions['runtime_select_columns'].get(row[0], ()),
            row[1] in additions['runtime_insert_columns'].get(row[0], ()),
            row[1] in additions['runtime_update_columns'].get(row[0], ()), False, '') for row in cursor.fetchall())
        cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname=ANY(%s) AND (has_table_privilege(%s,c.oid,'SELECT')
                OR has_table_privilege(%s,c.oid,'INSERT') OR has_table_privilege(%s,c.oid,'UPDATE')
                OR has_table_privilege(%s,c.oid,'DELETE') OR has_table_privilege(%s,c.oid,'TRUNCATE')
                OR has_table_privilege(%s,c.oid,'TRIGGER') OR has_table_privilege(%s,c.oid,'REFERENCES')))
            AND NOT EXISTS(SELECT 1 FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace,
                LATERAL pg_catalog.aclexplode(a.attacl) x WHERE n.nspname=%s AND c.relname=ANY(%s)
                    AND x.grantee=%s AND x.is_grantable)""",
            [schema, list(additions['protected_tables'])] + [runtime_role] * 7
                + [schema, list(additions['protected_tables']), runtime_oid])
        checks['approval_runtime_no_table_grants_or_grant_options'] = cursor.fetchone()[0]
        for table in additions['runtime_sequences']:
            cursor.execute("""SELECT has_sequence_privilege(%s,s.oid,'USAGE')
                AND NOT has_sequence_privilege(%s,s.oid,'SELECT') AND NOT has_sequence_privilege(%s,s.oid,'UPDATE')
                AND NOT EXISTS(SELECT 1 FROM pg_catalog.aclexplode(s.relacl) x WHERE x.grantee=%s AND x.is_grantable)
                FROM pg_catalog.pg_class s WHERE s.oid=pg_catalog.pg_get_serial_sequence(%s,'id')::regclass""",
                [runtime_role] * 3 + [runtime_oid, _identifier(schema) + '.' + _identifier(table)])
            checks[table + '_runtime_native_sequence_acl'] = cursor.fetchall() == [(True,)]
    return {'checks': checks, 'passed': all(checks.values()), 'function_oid': function_oids['mra_standard_proof_retire'],
            'function_sha256': retire['sha256'], 'scope_function_sha256': scope['sha256'],
            'lock_function_sha256': lock_function['sha256'],
            'approval_scope_verified': all(checks.values()),
            'installation_allowed': False, 'production_eligible': False, 'content_rls_verified': False}
