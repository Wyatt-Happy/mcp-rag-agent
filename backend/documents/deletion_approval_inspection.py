"""Read-only additions to the one exact cleanup/approval artifact inspection."""
from django.db.migrations.loader import MigrationLoader

from operations.database_roles import DatabaseRoleError, _identifier
from documents.deletion_approval_artifacts import DELETION_APPROVAL_HISTORY_TABLE


def _deletion_approval_constraints(cursor, schema):
    models = [model for model in MigrationLoader(None).project_state().apps.get_models()
              if model._meta.db_table in {DELETION_APPROVAL_HISTORY_TABLE,
                  'documents_standardproofretention', 'documents_standardproofretentionevent'}]
    tables = [model._meta.db_table for model in models]
    if set(tables) != {DELETION_APPROVAL_HISTORY_TABLE,
            'documents_standardproofretention', 'documents_standardproofretentionevent'}:
        raise DatabaseRoleError('deletion_approval_schema_missing')
    checks = {}
    foreign = {}
    unique = {}
    for model in models:
        table = model._meta.db_table
        for field in model._meta.local_fields:
            if field.get_internal_type() in {'PositiveIntegerField', 'PositiveBigIntegerField'}:
                expression = f'({field.column} >= 0)'
                checks[(table, '@implicit:' + expression)] = expression
            if field.is_relation:
                foreign[(table, field.column)] = (field.target_field.model._meta.db_table, field.target_field.column)
        for constraint in model._meta.constraints:
            if hasattr(constraint, 'fields'):
                unique[(table, constraint.name)] = tuple(model._meta.get_field(name).column for name in constraint.fields)
    history = DELETION_APPROVAL_HISTORY_TABLE
    checks.update({
        (history, 'deletion_approval_revisions_positive'):
            '((identity_revision >= 1) AND (policy_version >= 1) AND (requested_revision >= 1))',
        (history, 'deletion_approval_mfa_positive'):
            '((mfa_revision IS NULL) OR (mfa_revision >= 1))',
        (history, 'deletion_approval_previous_earlier'):
            '((previous_revision IS NULL) OR ((previous_revision >= 1) AND (previous_revision < requested_revision)))',
        (history, 'deletion_approval_reason_encoding_known'):
            "(((reason_encoding)::text = 'mra-deletion-reason-v1'::text) AND ((reason_sha256)::text ~ '^[0-9a-f]{64}$'::text))",
        (history, 'deletion_approval_origin_known'):
            "(((mfa_revision IS NOT NULL) AND ((origin)::text = 'authenticated'::text)) OR "
            "((continue_retirement_id IS NULL) AND (mfa_revision IS NULL) AND "
            "((origin)::text = 'migration_snapshot'::text) AND (previous_revision IS NULL)))",
        ('documents_standardproofretention', 'standard_retention_revision_positive'): '(revision >= 1)',
        ('documents_standardproofretentionevent', 'standard_retention_event_revision_positive'): '(revision >= 1)',
        ('documents_standardproofretentionevent', 'standard_retention_event_reason_required'):
            "(NOT ((reason)::text = ''::text))",
    })
    cursor.execute("""SELECT c.relname,k.conname,k.contype,
        ARRAY(SELECT a.attname FROM pg_catalog.unnest(k.conkey) WITH ORDINALITY keys(num,pos)
            JOIN pg_catalog.pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=keys.num ORDER BY keys.pos),
        pg_catalog.pg_get_expr(k.conbin,k.conrelid),k.convalidated,k.condeferrable,k.condeferred,
        dest.relname,ARRAY(SELECT a.attname FROM pg_catalog.unnest(k.confkey) WITH ORDINALITY keys(num,pos)
            JOIN pg_catalog.pg_attribute a ON a.attrelid=k.confrelid AND a.attnum=keys.num ORDER BY keys.pos),
        k.confdeltype,k.confupdtype,dest.relnamespace=c.relnamespace
        FROM pg_catalog.pg_constraint k JOIN pg_catalog.pg_class c ON c.oid=k.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace LEFT JOIN pg_catalog.pg_class dest ON dest.oid=k.confrelid
        WHERE n.nspname=%s AND c.relname=ANY(%s) AND k.contype<>'t'""", [schema, tables])
    rows = cursor.fetchall()
    actual_checks = {(row[0], row[1] if (row[0], row[1]) in checks else '@implicit:' + row[4]): row[4]
        for row in rows if row[2] == 'c' and row[5] and not row[6] and not row[7]}
    actual_foreign = {(row[0], row[3][0]): (row[8], row[9][0]) for row in rows if row[2] == 'f'
        and row[5] and row[6] and row[7] and row[10:13] == ('a', 'a', True)
        and len(row[3]) == len(row[9]) == 1}
    actual_primary = {(row[0], row[1]): tuple(row[3]) for row in rows
        if row[2] == 'p' and row[5] and not row[6] and not row[7]}
    actual_unique = {(row[0], row[1]): tuple(row[3]) for row in rows
        if row[2] == 'u' and row[5] and not row[6] and not row[7]}
    cursor.execute("""SELECT c.relname,i.relname,x.indisunique,x.indisvalid,x.indisready,x.indimmediate,
        ARRAY(SELECT a.attname FROM pg_catalog.unnest(x.indkey) WITH ORDINALITY keys(num,pos)
            JOIN pg_catalog.pg_attribute a ON a.attrelid=x.indrelid AND a.attnum=keys.num ORDER BY keys.pos),
        x.indpred IS NULL,x.indexprs IS NULL
        FROM pg_catalog.pg_index x JOIN pg_catalog.pg_class c ON c.oid=x.indrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_class i ON i.oid=x.indexrelid
        WHERE n.nspname=%s AND c.relname=ANY(%s) AND x.indisunique AND NOT x.indisprimary""", [schema, tables])
    actual_indexes = {(row[0], row[1]): tuple(row[6]) for row in cursor.fetchall()
                      if all(row[2:6]) and row[7] and row[8]}
    return (actual_checks == checks and actual_foreign == foreign and actual_unique == unique
        and actual_indexes == unique and actual_primary == {(table, table + '_pkey'): ('id',) for table in tables}
        and sum(row[2] == 'c' for row in rows) == len(checks)
        and sum(row[2] == 'f' for row in rows) == len(foreign)
        and all(row[2] in {'p', 'f', 'c', 'u'} for row in rows))


def inspect_deletion_approval_additions(cursor, contract, roles, schema):
    """Return only additions; the caller composes all ACL/RLS/dependency checks."""
    checks = {}
    function_oids = {}
    role_oids = {kind: roles[name][0] for kind, name in contract['role_names'].items()}
    all_functions = {**contract['functions'], **contract['guard_specs']['functions']}
    for name, expected in all_functions.items():
        cursor.execute("""SELECT p.oid,p.prosrc,p.proowner,l.lanname,p.provolatile,p.proparallel,p.proleakproof,
            p.prosecdef,p.proisstrict,p.proconfig,p.proargnames,p.prorettype,p.proargtypes::text,p.pronargs,
            p.pronargdefaults,p.prokind,p.proretset,p.proallargtypes,p.proargmodes,p.provariadic,p.prosupport::oid,p.protrftypes
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_language l ON l.oid=p.prolang WHERE n.nspname=%s AND p.proname=%s""", [schema, name])
        functions = cursor.fetchall()
        oid = functions[0][0] if len(functions) == 1 else 0
        function_oids[name] = oid
        argnames = expected['argnames']
        body = expected['body'] if name in contract['guard_specs']['functions'] else '\n' + expected['body'] + '\n'
        checks[name + '_exact_source'] = len(functions) == 1 and functions[0][1:] == (
            body, role_oids[expected['owner_kind']], 'plpgsql', 'v', 'u', False, expected['definer'], False,
            expected['configs'], argnames, expected['return_type'], expected['argtypes'],
            len(argnames or ()), 0, 'f', False, None, None, 0, 0, None)
        allowed = [role_oids[kind] for kind in expected['executor_kinds']]
        cursor.execute("""SELECT a.grantee,a.grantor,a.privilege_type,a.is_grantable FROM pg_catalog.pg_proc p,
            LATERAL pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a WHERE p.oid=%s""", [oid])
        owner = role_oids[expected['owner_kind']]
        actual_acl = cursor.fetchall()
        checks[name + '_exact_acl'] = set(actual_acl) == {(role, owner, 'EXECUTE', False) for role in allowed}
    expected_triggers = {(item['table'], item['name']): item for item in contract['guard_specs']['triggers']}
    tables = sorted({item['table'] for item in contract['guard_specs']['triggers']})
    cursor.execute("""SELECT t.oid,c.relname,t.tgname,t.tgtype,t.tgfoid,t.tgconstraint,
        t.tgdeferrable,t.tginitdeferred,t.tgenabled='A' AND t.tgnargs=0 AND t.tgargs=''::bytea
        AND t.tgattr=''::int2vector AND t.tgqual IS NULL AND t.tgconstrrelid=0 AND t.tgparentid=0
        AND c.relowner=%s AND NOT t.tgisinternal,
        k.contype,k.condeferrable,k.condeferred,k.convalidated,k.conrelid=t.tgrelid
        FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace LEFT JOIN pg_catalog.pg_constraint k ON k.oid=t.tgconstraint
        WHERE n.nspname=%s AND c.relname=ANY(%s) AND t.tgname=ANY(%s)""",
        [role_oids['owner'], schema, tables, sorted({key[1] for key in expected_triggers})])
    triggers = cursor.fetchall()
    exact_triggers = []
    seen = set()
    for row in triggers:
        key = (row[1], row[2])
        expected = expected_triggers.get(key)
        if expected is None or key in seen:
            continue
        constraint = (row[5] != 0 and row[9:] == ('t', True, True, True, True)
                      if expected['constraint'] else row[5] == 0 and all(value is None for value in row[9:]))
        if (row[3] == expected['type'] and row[4] == function_oids[row[2]]
                and row[6:9] == (expected['deferrable'], expected['deferred'], True) and constraint):
            exact_triggers.append(row[0])
            seen.add(key)
    checks['deletion_approval_exact_guards'] = len(triggers) == len(expected_triggers) and seen == set(expected_triggers)
    checks['deletion_approval_exact_native_constraints'] = _deletion_approval_constraints(cursor, schema)
    # Defaults/computed columns can execute arbitrary code even if table types
    # and the guard source match. Only Django's native approval ID sequence is
    # allowed; all other additions have literal/ORM defaults, never SQL code.
    cursor.execute("""SELECT a.attname,a.attgenerated,a.attidentity,pg_catalog.pg_get_expr(d.adbin,d.adrelid),
        pg_catalog.pg_get_serial_sequence(pg_catalog.format('%%I.%%I',n.nspname,c.relname),a.attname)::regclass::oid
        FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE n.nspname=%s AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped""", [schema, DELETION_APPROVAL_HISTORY_TABLE])
    attributes = cursor.fetchall()
    id_columns = [row for row in attributes if row[0] == 'id']
    checks['deletion_approval_native_defaults'] = (len(id_columns) == 1
        and all(row[1] == '' and (row[0] == 'id'
            or row[2] == '' and row[3] is None) for row in attributes))
    cursor.execute("""SELECT a.attnotnull AND a.atttypid=20 AND s.seqtypid=20
        AND seq.relowner=%s AND seq.relnamespace=n.oid AND seq.relkind='S'
        AND EXISTS(SELECT 1 FROM pg_catalog.pg_depend x WHERE x.classid='pg_catalog.pg_class'::regclass
            AND x.objid=seq.oid AND x.refclassid='pg_catalog.pg_class'::regclass AND x.refobjid=c.oid
            AND x.refobjsubid=a.attnum AND x.deptype IN ('a','i'))
        AND ((a.attidentity IN ('a','d') AND d.oid IS NULL) OR (a.attidentity=''
            AND pg_catalog.pg_get_expr(d.adbin,d.adrelid)=pg_catalog.format('nextval(%%L::regclass)',seq.oid::regclass::text)))
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid AND a.attname='id' AND NOT a.attisdropped
        LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        LEFT JOIN pg_catalog.pg_class seq ON seq.oid=pg_catalog.pg_get_serial_sequence(
            pg_catalog.format('%%I.%%I',n.nspname,c.relname),'id')::regclass::oid
        LEFT JOIN pg_catalog.pg_sequence s ON s.seqrelid=seq.oid
        WHERE n.nspname=%s AND c.relname=%s""", [role_oids['owner'], schema, DELETION_APPROVAL_HISTORY_TABLE])
    checks['deletion_approval_native_sequence_binding'] = cursor.fetchall() == [(True,)]
    return {'checks': checks, 'function_oids': function_oids, 'guard_oids': exact_triggers,
            'definer_oids': [function_oids[name] for name, expected in all_functions.items() if expected['definer']],
            'scope_function_oids': [function_oids['mra_deletion_approval_scope']]}


def inspect_deletion_approval_scope(*, runtime_role, cleanup_role, owner_role, database_name,
                                   schema='public', using='default'):
    """Approval service entry: accept only the one combined exact installation."""
    from .standard_cleanup_inspection import inspect_standard_proof_cleanup
    result = inspect_standard_proof_cleanup(runtime_role=runtime_role, cleanup_role=cleanup_role,
        owner_role=owner_role, database_name=database_name, schema=schema, using=using)
    if not result.get('approval_scope_verified', False):
        result = {**result, 'passed': False}
    return result
