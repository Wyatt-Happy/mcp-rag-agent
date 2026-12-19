"""Bounded offline quality/publication history checks, never recovery approval."""
import hashlib
import json
import math
import re
from datetime import timedelta
from time import monotonic

from django.db import connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from documents.models import Document, DocumentDeletion, DocumentVersion
from ingestion.artifact_publication_policy import ARTIFACT_PUBLICATION_TABLE
from ingestion.artifact_review_policy import ARTIFACT_REVIEW_FIELDS, ARTIFACT_REVIEW_LIMIT, ARTIFACT_REVIEW_TABLE
from ingestion.models import ContentChunk, ParseArtifact, ParseTask
from ingestion.publication import artifact_execution_accepted
from knowledge_bases.models import KnowledgeBase, Organization, Project
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from retrieval.models import IndexGeneration
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_index_inventory import _Incomplete, _budget, _inventory_visibility


REVIEW_EVENT_KEYS = frozenset(('schema_version', 'artifact_id', 'revision', 'immutable_sha256',
    'previous_sha256', 'actor_id', 'identity_revision', 'mfa_revision', 'knowledge_base_id',
    'project_id', 'policy_version', 'decision'))
PUBLICATION_EVENT_KEYS = frozenset(('schema_version', 'artifact_id', 'version_id', 'knowledge_base_id',
    'project_id', 'policy_version', 'immutable_sha256', 'actor_id', 'identity_revision',
    'mfa_revision', 'generation_id', 'published_at', 'authenticated_until', 'review_revision'))
DECISION_KEYS = frozenset(('quality_status', 'reviewed_by_id', 'reviewed_at', 'notes_sha256'))


def _positive(value):
    return type(value) is int and 0 < value < 2**63


def _hash(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _time(value):
    if type(value) is not str or len(value) > 64:
        return None
    try:
        parsed = parse_datetime(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return parsed if parsed is not None and timezone.is_aware(parsed) else None


def _history_visibility(deadline, *, schemas=None):
    _budget(deadline)
    if schemas is None:
        schemas = {table: [('artifact_id', 20, -1, True, '', ''),
            (secondary, 20, -1, True, '', ''), ('payload', 3802, -1, True, '', ''),
            ('sha256', 25, -1, True, '', '')] for table, secondary in (
                (ARTIFACT_REVIEW_TABLE, 'revision'), (ARTIFACT_PUBLICATION_TABLE, 'generation_id'))}
    names = list(schemas)
    with connection.cursor() as cursor:
        cursor.execute("""SELECT c.relname,c.oid::text,c.relkind,c.relrowsecurity,c.relforcerowsecurity,
                c.relhassubclass,c.relispartition,
                EXISTS(SELECT 1 FROM pg_catalog.pg_inherits i WHERE i.inhrelid=c.oid OR i.inhparent=c.oid),
                pg_catalog.has_table_privilege(c.oid,'SELECT'),
                pg_catalog.to_regclass(c.relname::text)::oid=c.oid,
                current_user,session_user,pg_catalog.current_database()
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relname=ANY(%s) ORDER BY c.relname""", [names])
        rows = cursor.fetchall()
        if any(row[2] != 'r' or any(row[index] is not False for index in (3, 4, 5, 6, 7))
                or row[8] is not True or row[9] is not True for row in rows):
            raise _Incomplete('artifact_history_visibility_unverified')
        for row in rows:
            cursor.execute("""SELECT attname,atttypid,atttypmod,attnotnull,attgenerated,attidentity
                FROM pg_catalog.pg_attribute WHERE attrelid=%s::oid
                    AND attnum>0 AND NOT attisdropped ORDER BY attnum""", [row[1]])
            if cursor.fetchall() != schemas[row[0]]:
                raise _Incomplete('artifact_history_schema_unverified')
        cursor.execute("SELECT pg_catalog.current_setting('TimeZone')")
        if cursor.fetchone() != ('UTC',):
            raise _Incomplete('artifact_history_timezone_unverified')
    _budget(deadline)
    return rows


def _history_snapshot(library_id, max_rows, deadline):
    visibility = _inventory_visibility(deadline, models=(ParseTask, ParseArtifact, ContentChunk,
        DocumentVersion, Document, DocumentDeletion, KnowledgeBase, Project, Organization, IndexGeneration))
    history_visibility = _history_visibility(deadline)
    remaining, tables = max_rows, {}

    def collect(name, query):
        nonlocal remaining
        _budget(deadline)
        rows = list(query.order_by('pk')[:remaining + 1])
        _budget(deadline)
        if len(rows) > remaining:
            raise _Incomplete('row_limit')
        remaining -= len(rows)
        tables[name] = rows
        return rows

    history = {}
    for table, *_ in history_visibility:
        _budget(deadline)
        secondary = 'revision' if table == ARTIFACT_REVIEW_TABLE else 'generation_id'
        # The names above are fixed constants, never caller-provided identifiers.
        with connection.cursor() as cursor:
            cursor.execute(f"""SELECT e.artifact_id,e.{secondary},
                    CASE WHEN pg_catalog.octet_length(e.payload::text)<=16384 THEN e.payload ELSE NULL END,
                    e.sha256,CASE WHEN pg_catalog.octet_length(e.payload::text)<=16384 THEN
                        pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(e.payload::text,'UTF8')),'hex')
                        ELSE NULL END
                FROM public.{table} e LEFT JOIN public.ingestion_parseartifact a ON a.id=e.artifact_id
                LEFT JOIN public.ingestion_parsetask t ON t.id=a.task_id
                LEFT JOIN public.documents_documentversion v ON v.id=t.version_id
                LEFT JOIN public.documents_document d ON d.id=v.document_id
                WHERE d.knowledge_base_id=%s OR e.payload->'knowledge_base_id'=pg_catalog.to_jsonb(%s::bigint)
                    OR d.id IS NULL ORDER BY e.artifact_id,e.{secondary} LIMIT %s""",
                [library_id, library_id, remaining + 1])
            rows = cursor.fetchall()
        _budget(deadline)
        if len(rows) > remaining:
            raise _Incomplete('row_limit')
        remaining -= len(rows)
        history[table] = rows
    ids = {row[0] for rows in history.values() for row in rows}
    from django.db.models import Q
    artifacts = collect('artifacts', ParseArtifact.objects.filter(
        Q(task__version__document__knowledge_base_id=library_id) | Q(pk__in=ids)).select_related(
            'task__version__document__knowledge_base__project__organization', 'task__version__deletion_request'))
    artifact_ids = [row.pk for row in artifacts]
    collect('chunks', ContentChunk.objects.filter(parse_artifact_id__in=artifact_ids))
    generation_ids = [row[1] for row in history.get(ARTIFACT_PUBLICATION_TABLE, [])]
    collect('generations', IndexGeneration.objects.filter(pk__in=generation_ids))
    _budget(deadline)
    excluded = ','.join("'" + field + "'" for field in ARTIFACT_REVIEW_FIELDS)
    with connection.cursor() as cursor:
        # Same six source fields and lifecycle exclusions as the private review
        # digest; PostgreSQL hashes its own jsonb representation in UTC.
        cursor.execute(f"""SELECT a.id,pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
                pg_catalog.jsonb_build_object('task',
                    (pg_catalog.to_jsonb(t)-ARRAY['updated_at','sandbox_record'])||
                    pg_catalog.jsonb_build_object('sandbox_record',t.sandbox_record-'native_cleanup'),
                    'artifact',pg_catalog.to_jsonb(a)-ARRAY[{excluded}],
                    'source',pg_catalog.jsonb_build_object('id',v.id,'document_id',v.document_id,
                        'object_key',v.object_key,'sha256',v.sha256,'size',v.size),
                    'chunks',(SELECT pg_catalog.jsonb_agg(pg_catalog.to_jsonb(c)-'is_current' ORDER BY c.id)
                        FROM (SELECT * FROM public.ingestion_contentchunk
                            WHERE parse_artifact_id=a.id ORDER BY id LIMIT %s) c))::text,'UTF8')),'hex')
            FROM public.ingestion_parseartifact a JOIN public.ingestion_parsetask t ON t.id=a.task_id
            JOIN public.documents_documentversion v ON v.id=t.version_id
            WHERE a.id=ANY(%s::bigint[]) ORDER BY a.id""", [max_rows + 1, artifact_ids])
        fingerprints = cursor.fetchall()
    _budget(deadline)
    if len(fingerprints) != len(artifacts):
        raise Conflict('Recovered artifact source changed during inspection')
    payload = {'visibility': visibility, 'history_visibility': history_visibility,
        'history': history, 'fingerprints': fingerprints,
        **{name: [{field.attname: getattr(row, field.attname) for field in row._meta.concrete_fields}
            for row in rows] for name, rows in tables.items()},
        'sources': {str(row.pk): {'version': {field.attname: getattr(row.task.version, field.attname)
            for field in row.task.version._meta.concrete_fields},
            'task': {field.attname: getattr(row.task, field.attname) for field in row.task._meta.concrete_fields},
            'knowledge_base_id': row.task.version.document.knowledge_base_id,
            'project_id': row.task.version.document.knowledge_base.project_id,
            'deletion_status': getattr(getattr(row.task.version, 'deletion_request', None), 'status', None)}
            for row in artifacts}}
    snapshot_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True,
        separators=(',', ':'), default=str, allow_nan=False).encode()).hexdigest()
    _budget(deadline)
    return {**tables, 'history': history, 'fingerprints': dict(fingerprints),
        'present': {row[0] for row in history_visibility}, 'sha256': snapshot_hash}


def _event_payload(row, keys, schema, artifact, snapshot, library_id):
    payload = row[2]
    if type(payload) is str:
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            return None
    if (type(payload) is not dict or set(payload) != keys or payload.get('schema_version') != schema
            or not _hash(row[3]) or row[3] != row[4] or payload.get('artifact_id') != artifact.pk
            or type(payload.get('artifact_id')) is not int
            or payload.get('knowledge_base_id') != library_id
            or payload.get('project_id') != artifact.task.version.document.knowledge_base.project_id
            or payload.get('immutable_sha256') != snapshot['fingerprints'].get(artifact.pk)
            or any(not _positive(payload.get(name)) for name in (
                'actor_id', 'identity_revision', 'mfa_revision', 'knowledge_base_id', 'project_id', 'policy_version'))
            or payload['actor_id'] == artifact.task.source_actor_id):
        return None
    return payload


def _history_mismatches(snapshot, library_id, deadline):
    mismatches = dict.fromkeys(('cross_library_history', 'review_events', 'review_chains',
        'review_decisions', 'missing_review_history', 'publication_events', 'publication_sources',
        'missing_publication_history', 'artifact_sources'), 0)
    unverified = dict.fromkeys(('unbound_history', 'retired_history', 'review_table_absent',
        'publication_table_absent'), 0)
    artifacts = {row.pk: row for row in snapshot['artifacts']}
    generations = {row.pk: row for row in snapshot['generations']}
    reviews, publications = {}, {}
    retired = set()
    for artifact in artifacts.values():
        if getattr(getattr(artifact.task.version, 'deletion_request', None), 'status', None) == 'core_purged':
            retired.add(artifact.pk)
    unverified['retired_history'] = len(retired)
    for table, rows in snapshot['history'].items():
        for row in rows:
            _budget(deadline)
            artifact = artifacts.get(row[0])
            if artifact is None:
                unverified['unbound_history'] += 1
                continue
            if artifact.task.version.document.knowledge_base_id != library_id:
                mismatches['cross_library_history'] += 1
                continue
            if artifact.pk in retired:
                continue
            if table == ARTIFACT_REVIEW_TABLE:
                reviews.setdefault(artifact.pk, []).append(row)
            else:
                publications.setdefault(artifact.pk, []).append(row)
    for artifact in artifacts.values():
        _budget(deadline)
        if artifact.pk in retired or artifact.task.version.document.knowledge_base_id != library_id:
            continue
        if artifact.created_at is None or not timezone.is_aware(artifact.created_at):
            mismatches['artifact_sources'] += 1
            continue
        chain = reviews.get(artifact.pk, [])
        previous, latest, previous_time = '', None, artifact.created_at
        for revision, row in enumerate(chain, 1):
            _budget(deadline)
            payload = _event_payload(row, REVIEW_EVENT_KEYS, 'artifact_review/v1', artifact, snapshot, library_id)
            if (payload is None or type(row[1]) is not int or row[1] != revision or revision > ARTIFACT_REVIEW_LIMIT
                    or type(payload.get('revision')) is not int or payload['revision'] != revision
                    or payload.get('previous_sha256') != previous):
                mismatches['review_chains'] += 1
                previous, latest = row[3], None
                continue
            decision = payload['decision']
            decision_time = _time(decision.get('reviewed_at')) if type(decision) is dict else None
            if (type(decision) is not dict or set(decision) != DECISION_KEYS
                    or decision.get('quality_status') not in ('approved', 'rejected')
                    or type(decision.get('reviewed_by_id')) is not int or decision['reviewed_by_id'] != payload['actor_id']
                    or decision_time is None or decision_time < previous_time
                    or decision_time > timezone.now() or not _hash(decision.get('notes_sha256'))):
                mismatches['review_events'] += 1
                latest = None
            else:
                latest = decision
                previous_time = decision_time
            previous = row[3]
        native = type(artifact.task.sandbox_record) is dict and 'native_product' in artifact.task.sandbox_record
        if chain:
            notes_hash = hashlib.sha256(artifact.review_notes.encode('utf-8')).hexdigest()
            if (latest is None or latest['quality_status'] != artifact.quality_status
                    or latest['reviewed_by_id'] != artifact.reviewed_by_id
                    or _time(latest['reviewed_at']) != artifact.reviewed_at or latest['notes_sha256'] != notes_hash):
                mismatches['review_decisions'] += 1
        elif native and (artifact.quality_status in ('approved', 'rejected')
                or artifact.reviewed_by_id is not None or artifact.reviewed_at is not None or artifact.review_notes):
            counter = unverified if ARTIFACT_REVIEW_TABLE not in snapshot['present'] else mismatches
            counter['review_table_absent' if counter is unverified else 'missing_review_history'] += 1
        receipts = publications.get(artifact.pk, [])
        if native and artifact.task.version.status == 'searchable' and not receipts:
            counter = unverified if ARTIFACT_PUBLICATION_TABLE not in snapshot['present'] else mismatches
            counter['publication_table_absent' if counter is unverified else 'missing_publication_history'] += 1
        if len(receipts) > 1:
            mismatches['publication_events'] += 1
        for row in receipts:
            payload = _event_payload(row, PUBLICATION_EVENT_KEYS, 'artifact_publication/v1', artifact, snapshot, library_id)
            if payload is None:
                mismatches['publication_events'] += 1
                continue
            published, deadline_at = _time(payload['published_at']), _time(payload['authenticated_until'])
            if (not _positive(row[1]) or type(payload['generation_id']) is not int
                    or payload['generation_id'] != row[1] or type(payload['version_id']) is not int
                    or payload['version_id'] != artifact.task.version_id
                    or type(payload['review_revision']) is not int or payload['review_revision'] != len(chain)
                    or published is None or deadline_at is None or not published < deadline_at <= published + timedelta(seconds=65)
                    or published < previous_time or published > timezone.now()):
                mismatches['publication_events'] += 1
            generation = generations.get(row[1])
            product = artifact.task.sandbox_record.get('native_product') if native else None
            if (generation is None or generation.knowledge_base_id != library_id
                    or generation.status not in ('active', 'superseded') or generation.published_at is None
                    or generation.build_finished_at is None or not artifact_execution_accepted(artifact)
                    or artifact.task.sandbox_status != 'completed' or artifact.task.completed_at is None
                    or artifact.task.generation != 1 or artifact.task.attempt != 1 or artifact.task.parser != 'text'
                    or artifact.parser_version != 'native-text-source-v1'
                    or artifact.source_sha256 != artifact.task.version.sha256
                    or type(product) is not dict or type(product.get('artifact_id')) is not int
                    or product['artifact_id'] != artifact.pk
                    or published is not None and generation.published_at > published):
                mismatches['publication_sources'] += 1
    return mismatches, unverified


@transaction.atomic
def recovery_artifact_history(actor, library_id, execution_id, *, max_rows=1000, budget_seconds=5):
    _offline()
    if (not _positive(library_id) or type(max_rows) is not int or not 1 <= max_rows <= 1000
            or type(budget_seconds) not in (int, float) or not math.isfinite(budget_seconds)
            or not 0 < budget_seconds <= 30):
        raise ValueError('Invalid offline artifact history bounds')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    report = {'execution_id': str(execution.pk), 'plan_sha256': observation[0]['plan_sha256'],
        'knowledge_base_id': library.pk, 'policy_version': policy_version,
        'status': 'incomplete', 'scan_complete': False, 'locally_consistent': False,
        'snapshot_sha256': None, 'scanned': {}, 'mismatches': {}, 'unverified': {}, 'reasons': [],
        'checked_against': 'restored_database_only', 'point_in_time': True,
        'release_ready': False, 'traffic_permitted': False, 'execution_permitted': False,
        'unverified_requirements': ['source_history_completeness_and_authenticity',
            'historical_human_authority_and_audit_seal', 'common_recovery_watermark',
            'publication_active_index_projection', 'deletion_retention_history',
            'current_source_bytes_and_authority', 'old_primary_fencing', 'full_recovery_approval']}
    deadline = monotonic() + budget_seconds
    try:
        snapshot = _history_snapshot(library.pk, max_rows, deadline)
        report['scanned'] = {name: len(snapshot[name]) for name in ('artifacts', 'chunks', 'generations')}
        report['scanned'].update({name: len(rows) for name, rows in snapshot['history'].items()})
        mismatches, unverified = _history_mismatches(snapshot, library.pk, deadline)
        if _history_snapshot(library.pk, max_rows, deadline)['sha256'] != snapshot['sha256']:
            raise Conflict('Recovered artifact history changed during inspection')
        unresolved = any(unverified.values())
        report.update(status='mismatch' if any(mismatches.values()) else 'requires_reconciliation' if unresolved else 'matched',
            scan_complete=True, locally_consistent=not any(mismatches.values()) and not unresolved,
            snapshot_sha256=snapshot['sha256'], mismatches=mismatches, unverified=unverified)
    except _Incomplete as incomplete:
        report['reasons'].append(str(incomplete))
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current) != observation:
        raise Conflict('Recovery policy or execution changed during artifact history inspection')
    if monotonic() >= deadline:
        report.update(status='incomplete', scan_complete=False, locally_consistent=False, snapshot_sha256=None)
        if 'time_budget' not in report['reasons']:
            report['reasons'].append('time_budget')
    return report
