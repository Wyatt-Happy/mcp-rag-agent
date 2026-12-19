"""Deletion-generation bindings used by fixed standard-proof cleanup artifacts."""
from datetime import datetime, timedelta

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.utils import timezone

from . import models
from .deletion_approval_binding import DELETION_APPROVAL_ENCODING, current_deletion_approval
from .governance import GovernanceConflict


STANDARD_CLEANUP_APPROVAL_COLUMNS = (
    'id', 'deletion_id', 'version_id', 'requested_revision', 'actor_id', 'identity_revision',
    'mfa_revision', 'policy_version', 'source_key', 'source_sha256', 'source_size', 'requested_at', 'registered_at',
    'origin', 'reason_encoding', 'reason_sha256', 'previous_revision', 'continue_retirement_id',
)


def _approval_reason_sql(deletion, revision, reason):
    return ("pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to('"
        + DELETION_APPROVAL_ENCODING + ":'||(" + deletion + ")::text||':'||(" + revision
        + ")::text||':reason:'||(" + reason + "),'UTF8')),'hex')")


def cleanup_current_approval_sql(operation='operation', approval='approval'):
    fields = {'deletion_id': 'id', 'version_id': 'version_id', 'requested_revision': 'requested_revision',
        'actor_id': 'requested_by_id', 'identity_revision': 'identity_revision', 'mfa_revision': 'mfa_revision',
        'policy_version': 'policy_version', 'source_key': 'source_key', 'source_sha256': 'source_sha256',
        'source_size': 'source_size', 'requested_at': 'requested_at'}
    bindings = ' AND '.join(f'{approval}.{name} IS NOT DISTINCT FROM {operation}.{field}'
                           for name, field in fields.items())
    return (f"{approval}.origin='authenticated' AND {approval}.mfa_revision IS NOT NULL AND "
        f"{approval}.reason_encoding='{DELETION_APPROVAL_ENCODING}' AND " + bindings
        + f' AND {approval}.reason_sha256='
        + _approval_reason_sql(operation + '.id', operation + '.requested_revision', operation + '.reason'))


def cleanup_approval_source_sql(approval='a', *, version='target.id', deletion='mra_deletion'):
    return (f'{approval}.deletion_id={deletion} AND {approval}.version_id={version} '
        f"AND {approval}.source_key=target.object_key AND {approval}.source_sha256=target.sha256 "
        f'AND {approval}.source_size=target.size '
        f"AND {approval}.origin IN ('authenticated','migration_snapshot') "
        f"AND {approval}.reason_encoding='{DELETION_APPROVAL_ENCODING}' "
        f"AND {approval}.reason_sha256 ~ '^[0-9a-f]{{64}}$'")


def cleanup_current_approval_lock_sql(namespace):
    columns = ','.join(STANDARD_CLEANUP_APPROVAL_COLUMNS)
    return f"""    SELECT {columns} INTO approval FROM {namespace}.documents_documentdeletionapproval
        WHERE deletion_id=mra_deletion AND requested_revision=mra_revision;
    IF NOT FOUND OR NOT COALESCE(({cleanup_current_approval_sql()}),false)
        OR operation.mfa_revision IS DISTINCT FROM mra_factor THEN
        RAISE EXCEPTION 'standard_cleanup_approval_history_changed' USING ERRCODE='42501';
    END IF;
"""


def cleanup_notice_approval_sql(namespace, *, retirement=None, maximum='mra_revision', retired=False):
    """Complete historical delete-event binding, independent of the current actor."""
    if type(retired) is not bool or retired and (retirement is not None or maximum != 'receipt.deletion_revision'):
        raise ValueError('Invalid retired deletion notification binding')
    continuation = ('a.continue_retirement_id IS NULL' if retirement is None else
        f"a.origin='authenticated' AND a.mfa_revision IS NOT NULL "
        f'AND a.continue_retirement_id={retirement}.id '
        f'AND a.requested_revision>{retirement}.deletion_revision '
        "AND NOT notice.payload?'reason'")
    reason = ("NOT notice.payload?'reason'" if retired or retirement is not None else
        "(notice.payload?'reason' AND "
        "pg_catalog.jsonb_typeof(notice.payload->'reason')='string' AND "
        "pg_catalog.length(notice.payload->>'reason') BETWEEN 1 AND 500 AND "
        "pg_catalog.btrim(notice.payload->>'reason')<>'' AND a.reason_sha256="
        + _approval_reason_sql('mra_deletion', 'a.requested_revision', "notice.payload->>'reason'") + ')')
    return (f'EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletionapproval a WHERE '
        + cleanup_approval_source_sql()
        + f' AND a.requested_revision<={maximum} AND {continuation} '
        "AND NOT EXISTS(SELECT 1 FROM pg_catalog.unnest(ARRAY['version_id','request_revision','actor_id','policy_version']) "
        "AS control(field_name) WHERE CASE WHEN pg_catalog.jsonb_typeof(notice.payload->control.field_name)='number' "
        "AND notice.payload->>control.field_name ~ '^[1-9][0-9]{0,18}$' "
        "THEN (notice.payload->>control.field_name)::numeric>9223372036854775807 ELSE true END) "
        "AND notice.payload->'version_id'=pg_catalog.to_jsonb(a.version_id) "
        "AND notice.payload->'request_revision'=pg_catalog.to_jsonb(a.requested_revision) "
        "AND notice.payload->'actor_id'=pg_catalog.to_jsonb(a.actor_id) "
        "AND notice.payload->'policy_version'=pg_catalog.to_jsonb(a.policy_version) "
        "AND notice.event_key='delete-core:'||a.version_id::text||':'||a.requested_revision::text "
        + f'AND {reason})')


def cleanup_projection_approval_sql(namespace, proof='proof'):
    return (f'EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletionapproval a WHERE '
        + cleanup_approval_source_sql()
        + f' AND {proof}.deletion_id=a.deletion_id AND {proof}.deletion_revision=a.requested_revision '
        + f'AND {proof}.generated_by_id=a.actor_id AND a.requested_revision<=mra_revision '
        + 'AND a.continue_retirement_id IS NULL)')


def cleanup_receipt_selection_sql(namespace):
    return f"""    IF (SELECT count(*) FROM {namespace}.documents_standardproofretirement
        WHERE deletion_id=mra_deletion AND version_id=target.id)>1 THEN
        RAISE EXCEPTION 'standard_cleanup_receipt_not_unique' USING ERRCODE='42501';
    END IF;
    SELECT * INTO receipt FROM {namespace}.documents_standardproofretirement
        WHERE deletion_id=mra_deletion AND version_id=target.id;
    IF approval.continue_retirement_id IS NOT NULL AND (NOT FOUND
        OR receipt.id IS DISTINCT FROM approval.continue_retirement_id
        OR receipt.deletion_revision>=mra_revision) THEN
        RAISE EXCEPTION 'standard_cleanup_continuation_changed' USING ERRCODE='42501';
    END IF;
    IF FOUND AND approval.continue_retirement_id IS NULL AND (
        receipt.deletion_revision IS DISTINCT FROM mra_revision OR receipt.actor_id IS DISTINCT FROM mra_subject) THEN
        RAISE EXCEPTION 'standard_cleanup_receipt_generation_changed' USING ERRCODE='42501';
    END IF;
"""


def cleanup_original_receipt_approval_sql(namespace):
    return (f'EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletionapproval a WHERE '
        + cleanup_approval_source_sql()
        + ' AND a.requested_revision=receipt.deletion_revision AND a.actor_id=receipt.actor_id '
        + 'AND a.continue_retirement_id IS NULL)')


def cleanup_continuation_inventory_sql(namespace):
    """Every direct continuation must have exactly one four-control notification."""
    return f"""        IF EXISTS(SELECT 1 FROM {namespace}.documents_documentdeletionapproval a
            WHERE a.continue_retirement_id=receipt.id AND (a.deletion_id IS DISTINCT FROM mra_deletion
                OR a.version_id IS DISTINCT FROM target.id OR a.origin IS DISTINCT FROM 'authenticated'
                OR a.mfa_revision IS NULL OR a.requested_revision<=receipt.deletion_revision
                OR a.requested_revision>mra_revision OR a.source_key IS DISTINCT FROM target.object_key
                OR a.source_sha256 IS DISTINCT FROM target.sha256 OR a.source_size IS DISTINCT FROM target.size
                OR a.reason_encoding IS DISTINCT FROM '{DELETION_APPROVAL_ENCODING}'
                OR COALESCE(a.reason_sha256,'') !~ '^[0-9a-f]{{64}}$'
                OR (SELECT count(*) FROM {namespace}.documents_documentevent n
                    WHERE n.version_id=target.id AND n.event_type='document.version.delete_core'
                        AND n.event_key='delete-core:'||target.id::text||':'||a.requested_revision::text
                        AND n.payload=pg_catalog.jsonb_build_object('version_id',target.id,
                            'request_revision',a.requested_revision,'actor_id',a.actor_id,'policy_version',a.policy_version))<>1)) THEN
            RAISE EXCEPTION 'standard_cleanup_continuation_inventory_changed' USING ERRCODE='42501';
        END IF;
        IF (SELECT count(*) FROM {namespace}.documents_documentevent WHERE version_id=target.id)
            <>pg_catalog.jsonb_array_length(receipt.manifest->'notifications')
                +(SELECT count(*) FROM {namespace}.documents_documentdeletionapproval
                    WHERE continue_retirement_id=receipt.id) THEN
            RAISE EXCEPTION 'standard_cleanup_notification_inventory_changed' USING ERRCODE='42501';
        END IF;
"""


def cleanup_receipt_policy_sql(namespace, *, inventory=False, insertion=False):
    expressions = [f"{namespace}.mra_standard_cleanup_scope('receipt_current'::text, deletion_revision, version_id, deletion_id)"]
    if not insertion:
        expressions.append(f"{namespace}.mra_standard_cleanup_scope('receipt_continue'::text, id, version_id, deletion_id)")
        if inventory:
            expressions.append(f"{namespace}.mra_standard_cleanup_scope('receipt_inventory'::text, version_id, deletion_id, NULL::bigint)")
    return '(' + ' OR '.join(expressions) + ')' if len(expressions) > 1 else expressions[0]


def verify_cleanup_projection_approval(proof, operation, version):
    approval = models.DocumentDeletionApproval.objects.filter(
        deletion_id=operation.pk, version_id=version.pk, requested_revision=proof.deletion_revision,
        actor_id=proof.generated_by_id).first()
    if (approval is None or approval.origin not in {'authenticated', 'migration_snapshot'}
            or approval.reason_encoding != DELETION_APPROVAL_ENCODING
            or approval.continue_retirement_id is not None or proof.deletion_id != operation.pk
            or not 0 < approval.requested_revision <= operation.requested_revision
            or approval.source_key != version.object_key or approval.source_sha256 != version.sha256
            or approval.source_size != version.size):
        raise GovernanceConflict('Standard cleanup projection approval history changed')
    return approval


def cleanup_receipt_binding(operation, approval):
    query = models.StandardProofRetirement.objects.filter(deletion_id=operation.pk, version_id=operation.version_id)
    if approval.continue_retirement_id is None:
        query = query.filter(deletion_revision=operation.requested_revision, actor_id=operation.requested_by_id)
    else:
        query = query.filter(pk=approval.continue_retirement_id,
                             deletion_revision__lt=operation.requested_revision, result='retired')
    receipt = query.values('id', 'deletion_id', 'deletion_revision', 'version_id', 'actor_id', 'retired_at', 'result').first()
    if approval.continue_retirement_id is not None and receipt is None:
        raise GovernanceConflict('Standard cleanup continuation receipt changed')
    return receipt


def verify_cleanup_approval(operation, actor):
    if not connection.in_atomic_block:
        raise GovernanceConflict('Standard cleanup requires an enclosing transaction')
    approval = current_deletion_approval(operation, actor=actor)
    if operation.mfa_revision != actor._mfa_revision:
        raise PermissionDenied('Standard cleanup approval MFA changed')
    return approval


def lock_cleanup_scope(actor, operation, expected_revision, *, schema='public'):
    """Authenticate the short context and acquire the complete fixed scope once."""
    from operations.database_roles import DatabaseRoleError, _identifier
    from .standard_cleanup_inspection import inspect_standard_proof_cleanup
    from .standard_cleanup_policy import STANDARD_CLEANUP_CONTEXT_KEYS, STANDARD_CLEANUP_TABLES
    namespace = _identifier(schema)
    if connection.vendor != 'postgresql':
        return None
    if not connection.in_atomic_block:
        raise GovernanceConflict('Standard cleanup scope requires an enclosing transaction')
    if operation.requested_revision != expected_revision:
        raise GovernanceConflict('Standard cleanup deletion revision changed')
    protected = tuple(dict.fromkeys((*STANDARD_CLEANUP_TABLES,
        'documents_standardproofretention', 'documents_standardproofretentionevent',
        'documents_documentdeletionapproval')))
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_catalog.current_setting(key,true) '
            'FROM pg_catalog.unnest(%s::text[]) AS keys(key)', [list(STANDARD_CLEANUP_CONTEXT_KEYS)])
        context = [row[0] or '' for row in cursor.fetchall()]
        cursor.execute('SELECT bool_or(pg_catalog.row_security_active(name::regclass)) '
            'FROM pg_catalog.unnest(%s::text[]) AS names(name)',
            [[namespace + '.' + _identifier(table) for table in protected]])
        filtered = cursor.fetchone()[0]
    if not any(context):
        if filtered:
            raise PermissionDenied('Complete standard cleanup scope is unavailable')
        return None
    expected = [str(actor.pk), str(actor._identity_revision), str(actor._mfa_revision),
        str(operation.pk), str(expected_revision), str(operation.version_id), '0']
    try:
        deadline = datetime.fromisoformat(context[-1])
        moment = timezone.now()
        if (context[:-1] != expected or not timezone.is_aware(deadline)
                or not moment < deadline <= moment + timedelta(seconds=65)):
            raise ValueError
    except (ValueError, TypeError):
        raise PermissionDenied('Standard cleanup scope context changed') from None
    with connection.cursor() as cursor:
        cursor.execute("""SELECT current_user,current_database(),r.rolname,o.rolname
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_roles r ON r.oid=p.proowner
            JOIN pg_catalog.pg_class c ON c.relnamespace=n.oid AND c.relname='documents_standardproofretirement'
            JOIN pg_catalog.pg_roles o ON o.oid=c.relowner
            WHERE n.nspname=%s AND p.proname='mra_standard_proof_retire' AND p.proargtypes='20 20'::oidvector""", [schema])
        binding = cursor.fetchall()
    if len(binding) != 1:
        raise GovernanceConflict('Standard cleanup artifacts are missing')
    runtime, database, cleanup, owner = binding[0]
    try:
        inspection = inspect_standard_proof_cleanup(runtime_role=runtime, cleanup_role=cleanup,
            owner_role=owner, database_name=database, schema=schema)
    except DatabaseRoleError:
        raise GovernanceConflict('Standard cleanup artifact binding changed') from None
    if not inspection['passed'] or not inspection.get('approval_scope_verified', False):
        raise GovernanceConflict('Standard cleanup artifact verification failed')
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT {namespace}.mra_standard_proof_lock_scope(%s,%s)',
            [operation.pk, expected_revision])
        if cursor.fetchone()[0] != operation.version_id:
            raise GovernanceConflict('Standard cleanup locked scope changed')
    if deadline <= timezone.now():
        raise PermissionDenied('Standard cleanup scope context expired')
    return deadline
