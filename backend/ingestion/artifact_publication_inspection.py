"""Exact publication extension catalog checks; installation remains external."""
from django.conf import settings

from operations.database_roles import DatabaseRoleError
from .artifact_publication_policy import ARTIFACT_PUBLICATION_TABLE


def artifact_publication_configuration(*, using='default'):
    from .artifact_review_inspection import artifact_review_configuration
    binding = artifact_review_configuration(using=using)
    if getattr(settings, 'MCP_RAG_ARTIFACT_PUBLICATION_DATABASE_BINDING', None) != binding:
        raise DatabaseRoleError('artifact_publication_binding_invalid')
    return binding


def inspect_artifact_publication_extension(cursor, plan, roles, checks):
    publication = plan.get('publication')
    if publication is None:
        return {'definer_oids': [], 'private_oids': [], 'runtime_oids': [], 'guard_oids': [], 'execution_oids': []}
    binding = artifact_publication_configuration()
    role_oid, owner_oid, runtime_oid = (roles[binding[key]][0] for key in (
        'review_role', 'owner_role', 'runtime_role'))
    from documents.deletion_worker_core import _inspect_core_function
    command = publication['commands'][0]
    command_oid = _inspect_core_function(cursor, name=command['name'], body=command['body'],
        owner_oid=role_oid, executors=[runtime_oid],
        argument_names=['mra_actor', 'mra_identity', 'mra_factor', 'mra_task',
            'mra_phase', 'mra_expected', 'mra_generation', 'mra_deadline'],
        argument_types='20 20 20 20 25 25 20 1184', return_type=3802,
        definer=True, schema='public', checks=checks)
    guard = publication['event_guard']
    guard_oid = _inspect_core_function(cursor, name=guard['name'], body=guard['body'],
        owner_oid=owner_oid, executors=[], argument_names=None, argument_types='',
        return_type=2279, definer=False, schema='public', checks=checks)
    commit = publication['commit_guard']
    commit_oid = _inspect_core_function(cursor, name=commit['name'], body=commit['body'],
        owner_oid=role_oid, executors=[], argument_names=None, argument_types='',
        return_type=2279, definer=True, schema='public', checks=checks)
    matcher = publication['matcher']
    matcher_oid = _inspect_core_function(cursor, name=matcher['name'], body=matcher['body'],
        owner_oid=role_oid, executors=[roles[binding['execution_role']][0]],
        argument_names=['mra_task'], argument_types='20', return_type=16,
        definer=True, schema='public', checks=checks)
    cursor.execute("""SELECT c.relowner,c.relkind,c.relpersistence,c.relhasrules,c.relispartition,
            c.relrowsecurity,c.relforcerowsecurity FROM pg_catalog.pg_class c
        WHERE c.oid=pg_catalog.to_regclass(%s)""", ['public.' + ARTIFACT_PUBLICATION_TABLE])
    checks['publication_event_table'] = cursor.fetchone() == (owner_oid, 'r', 'p', False, False, True, True)
    cursor.execute("""SELECT a.attname,a.atttypid,a.atttypmod,a.attnotnull,a.attgenerated,a.attidentity,a.atthasdef
        FROM pg_catalog.pg_attribute a WHERE a.attrelid=pg_catalog.to_regclass(%s)
            AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum""", ['public.' + ARTIFACT_PUBLICATION_TABLE])
    checks['publication_event_columns'] = cursor.fetchall() == [
        ('artifact_id', 20, -1, True, '', '', False), ('generation_id', 20, -1, True, '', '', False),
        ('payload', 3802, -1, True, '', '', False), ('sha256', 25, -1, True, '', '', False)]
    cursor.execute("""SELECT contype,convalidated,condeferrable,condeferred,
            pg_catalog.pg_get_constraintdef(oid,false)
        FROM pg_catalog.pg_constraint WHERE conrelid=pg_catalog.to_regclass(%s)""",
        ['public.' + ARTIFACT_PUBLICATION_TABLE])
    constraints = cursor.fetchall()
    expected = {
        ('p', True, False, False, 'PRIMARY KEY (artifact_id)'),
        ('f', True, False, False, 'FOREIGN KEY (artifact_id) REFERENCES ingestion_parseartifact(id)'),
        ('f', True, False, False, 'FOREIGN KEY (generation_id) REFERENCES retrieval_indexgeneration(id)'),
        ('c', True, False, False, "CHECK ((jsonb_typeof(payload) = 'object'::text))"),
        ('c', True, False, False, "CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text))"),
    }
    checks['publication_event_constraints'] = len(constraints) == len(expected) and set(constraints) == expected
    cursor.execute("""SELECT t.oid,c.relname,t.tgname,t.tgfoid,t.tgtype,t.tgenabled,
            t.tgdeferrable,t.tginitdeferred,t.tgnargs,t.tgargs,t.tgqual,t.tgattr::text,
            t.tgoldtable,t.tgnewtable,t.tgparentid
        FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'
            AND NOT t.tgisinternal AND (c.relname=%s OR t.tgname='mra_artifact_publication_commit')""",
        [ARTIFACT_PUBLICATION_TABLE])
    triggers = cursor.fetchall()
    actual = {(row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[8], bytes(row[9]), *row[10:])
        for row in triggers}
    suffix = (0, b'', None, '', None, None, 0)
    expected_triggers = {
        (ARTIFACT_PUBLICATION_TABLE, 'mra_artifact_publication_event_row', guard_oid, 31, 'A', False, False, *suffix),
        (ARTIFACT_PUBLICATION_TABLE, 'mra_artifact_publication_event_truncate', guard_oid, 34, 'A', False, False, *suffix),
        ('documents_documentversion', 'mra_artifact_publication_commit', commit_oid, 17, 'A', True, True, *suffix),
    }
    checks['publication_always_and_deferred_guards'] = len(triggers) == len(expected_triggers) and actual == expected_triggers
    cursor.execute("""SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.pg_attribute a
        WHERE a.attrelid=pg_catalog.to_regclass(%s) AND a.attnum>0 AND NOT a.attisdropped
            AND (pg_catalog.has_column_privilege(%s,a.attrelid,a.attnum,'SELECT')
                OR pg_catalog.has_column_privilege(%s,a.attrelid,a.attnum,'INSERT')
                OR pg_catalog.has_column_privilege(%s,a.attrelid,a.attnum,'UPDATE')))""",
        ['public.' + ARTIFACT_PUBLICATION_TABLE, binding['runtime_role'], binding['runtime_role'], binding['runtime_role']])
    checks['publication_no_runtime_event_access'] = cursor.fetchone()[0] is True
    return {'definer_oids': [command_oid, commit_oid, matcher_oid],
        'private_oids': [command_oid, commit_oid, matcher_oid], 'execution_oids': [matcher_oid],
        'runtime_oids': [command_oid], 'guard_oids': [row[0] for row in triggers]}
