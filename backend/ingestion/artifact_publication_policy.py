"""Finite native publication built on the reviewed human/source preflight."""
import hashlib

from operations.database_roles import DatabaseRoleError, _identifier
from .artifact_review_policy import (
    ARTIFACT_REVIEW_RESULT_FIELDS, artifact_review_authority_sql,
    artifact_review_event_guard, artifact_review_function, artifact_review_matches_function,
)


ARTIFACT_PUBLICATION_TABLE = 'ingestion_artifactpublicationevent'
ARTIFACT_PUBLICATION_RESULT_FIELDS = ARTIFACT_REVIEW_RESULT_FIELDS | {'version_status', 'knowledge_base_id'}


def _replace(source, old, new):
    if source.count(old) != 1:
        raise DatabaseRoleError('artifact_publication_predecessor_changed')
    return source.replace(old, new, 1)


def artifact_publication_columns():
    from retrieval.models import IndexedChunk, IndexGeneration
    return {ARTIFACT_PUBLICATION_TABLE: ('artifact_id', 'generation_id', 'payload', 'sha256'),
        **{model._meta.db_table: tuple(field.column for field in model._meta.local_fields)
            for model in (IndexedChunk, IndexGeneration)}}


def artifact_publication_function(*, review_role, using='default'):
    parent = artifact_review_function(review_role=review_role, using=using)
    body = _replace(parent['body'], 'DECLARE\n', """DECLARE
    mra_approved boolean := NULL; mra_notes text := '';
    mra_receipt public.ingestion_artifactpublicationevent%ROWTYPE; mra_publication jsonb;
""")
    body = _replace(body,
        "        OR (mra_expected IS NULL AND (mra_approved IS NOT NULL OR mra_notes<>''))\n"
        "        OR (mra_expected IS NOT NULL AND (mra_expected !~ '^[0-9a-f]{64}$' OR mra_approved IS NULL))",
        "        OR mra_phase IS NULL OR mra_phase NOT IN ('prepare','stage','scope','finalize')\n"
        "        OR (mra_phase='prepare' AND (mra_expected IS NOT NULL OR mra_generation IS NOT NULL))\n"
        "        OR (mra_phase<>'prepare' AND (mra_expected IS NULL OR mra_expected !~ '^[0-9a-f]{64}$'))\n"
        "        OR (mra_phase<>'finalize' AND mra_generation IS NOT NULL)\n"
        "        OR (mra_phase='finalize' AND (mra_generation IS NULL OR mra_generation<1))")
    body = _replace(body, "OR mra_version.status IS DISTINCT FROM 'review'",
        "OR mra_version.status NOT IN ('review','searchable')")
    body = _replace(body, "IF mra_approved IS TRUE AND mra_artifact.processing_record ? 'incomplete_pages'",
        "IF mra_artifact.processing_record ? 'incomplete_pages'")
    marker = '    SELECT count(*) INTO mra_count FROM public.ingestion_contentchunk WHERE version_id=mra_version.id;'
    body = _replace(body, marker, """    IF mra_phase='scope' THEN
        IF mra_version.status IS DISTINCT FROM 'searchable'
            OR mra_artifact.quality_status NOT IN ('ready','approved') THEN
            RAISE EXCEPTION 'artifact_publication_scope_changed' USING ERRCODE='42501'; END IF;
        RETURN pg_catalog.jsonb_build_object('scope_valid',true);
    END IF;
""" + marker)
    start = body.index('    IF mra_expected IS NOT NULL THEN\n')
    end = body.index('    IF mra_deadline<=pg_catalog.clock_timestamp()', start)
    replacement = f"""    SELECT count(*) INTO mra_count FROM public.ingestion_contentchunk WHERE parse_artifact_id=mra_artifact.id;
    IF mra_expected IS NOT NULL AND mra_expected IS DISTINCT FROM mra_immutable_sha256 THEN
        RAISE EXCEPTION 'artifact_publication_source_changed' USING ERRCODE='42501'; END IF;
    IF mra_count<1 OR NOT (mra_parse.status='done' AND mra_artifact.quality_status IN ('ready','approved')
        OR mra_parse.status='review' AND mra_artifact.quality_status='approved'
            AND mra_artifact.reviewed_by_id IS NOT NULL AND mra_artifact.reviewed_at IS NOT NULL)
        OR EXISTS(SELECT 1 FROM public.ingestion_contentchunk
            WHERE parse_artifact_id=mra_artifact.id AND NOT is_current)
        OR NOT EXISTS(SELECT 1 FROM public.knowledge_bases_knowledgebase
            WHERE id=mra_library AND published) THEN
        RAISE EXCEPTION 'artifact_publication_quality_invalid' USING ERRCODE='42501'; END IF;
    SELECT * INTO mra_receipt FROM public.{ARTIFACT_PUBLICATION_TABLE} WHERE artifact_id=mra_artifact.id;
    IF FOUND THEN
        IF mra_version.status IS DISTINCT FROM 'searchable'
            OR mra_receipt.sha256 IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(
                pg_catalog.convert_to(mra_receipt.payload::text,'UTF8')),'hex')
            OR mra_receipt.payload->>'schema_version' IS DISTINCT FROM 'artifact_publication/v1'
            OR mra_receipt.payload->'artifact_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_artifact.id)
            OR mra_receipt.payload->'version_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_version.id)
            OR mra_receipt.payload->'generation_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_receipt.generation_id)
            OR mra_receipt.payload->>'immutable_sha256' IS DISTINCT FROM mra_immutable_sha256
            OR mra_receipt.payload->'review_revision' IS DISTINCT FROM pg_catalog.to_jsonb(mra_revision)
            OR NOT EXISTS(SELECT 1 FROM public.retrieval_indexgeneration
                WHERE id=mra_receipt.generation_id AND knowledge_base_id=mra_library
                    AND status IN ('active','superseded')) THEN
            RAISE EXCEPTION 'artifact_publication_receipt_invalid' USING ERRCODE='42501'; END IF;
    ELSIF mra_version.status='searchable' AND mra_phase='prepare' THEN
        RAISE EXCEPTION 'artifact_publication_receipt_missing' USING ERRCODE='42501';
    END IF;
    IF mra_phase='stage' AND mra_version.status='review' THEN
        UPDATE public.documents_documentversion SET status='searchable' WHERE id=mra_version.id AND status='review';
        IF NOT FOUND THEN RAISE EXCEPTION 'artifact_publication_stage_changed' USING ERRCODE='42501'; END IF;
        mra_version.status:='searchable';
    END IF;
    IF mra_phase='finalize' THEN
        IF mra_version.status IS DISTINCT FROM 'searchable'
            OR NOT EXISTS(SELECT 1 FROM public.retrieval_indexgeneration g
                WHERE g.id=mra_generation AND g.knowledge_base_id=mra_library AND g.status='active'
                    AND g.build_finished_at IS NOT NULL AND g.published_at IS NOT NULL
                    AND g.chunk_count=(SELECT count(*) FROM public.retrieval_indexedchunk WHERE generation_id=g.id))
            OR (SELECT count(*) FROM public.retrieval_indexedchunk e
                JOIN public.ingestion_contentchunk c ON c.id=e.chunk_id
                WHERE e.generation_id=mra_generation AND c.parse_artifact_id=mra_artifact.id)<>mra_count
            OR EXISTS(SELECT 1 FROM public.ingestion_contentchunk c
                JOIN public.documents_documentversion v ON v.id=c.version_id
                JOIN public.documents_document d ON d.id=v.document_id
                WHERE d.knowledge_base_id=mra_library AND v.status='searchable' AND c.is_current
                    AND NOT EXISTS(SELECT 1 FROM public.documents_documentdeletion WHERE version_id=v.id)
                    AND NOT EXISTS(SELECT 1 FROM public.retrieval_indexedchunk e
                        WHERE e.generation_id=mra_generation AND e.chunk_id=c.id))
            OR EXISTS(SELECT 1 FROM public.retrieval_indexedchunk e
                JOIN public.ingestion_contentchunk c ON c.id=e.chunk_id
                JOIN public.documents_documentversion v ON v.id=c.version_id
                JOIN public.documents_document d ON d.id=v.document_id WHERE e.generation_id=mra_generation
                    AND (d.knowledge_base_id<>mra_library OR v.status<>'searchable' OR NOT c.is_current
                        OR EXISTS(SELECT 1 FROM public.documents_documentdeletion WHERE version_id=v.id))) THEN
            RAISE EXCEPTION 'artifact_publication_index_invalid' USING ERRCODE='42501'; END IF;
        IF mra_receipt.artifact_id IS NULL THEN
            mra_publication:=pg_catalog.jsonb_build_object('schema_version','artifact_publication/v1',
                'artifact_id',mra_artifact.id,'version_id',mra_version.id,'knowledge_base_id',mra_library,
                'project_id',mra_candidate.project_id,'policy_version',(
                    SELECT policy_version FROM public.knowledge_bases_knowledgebase WHERE id=mra_library),
                'immutable_sha256',mra_immutable_sha256,'actor_id',mra_actor,'identity_revision',mra_identity,
                'mfa_revision',mra_factor,'generation_id',mra_generation,'published_at',pg_catalog.clock_timestamp(),
                'authenticated_until',mra_deadline,'review_revision',mra_revision);
            INSERT INTO public.{ARTIFACT_PUBLICATION_TABLE}(artifact_id,generation_id,payload,sha256)
                VALUES(mra_artifact.id,mra_generation,mra_publication,pg_catalog.encode(pg_catalog.sha256(
                    pg_catalog.convert_to(mra_publication::text,'UTF8')),'hex'));
        END IF;
    END IF;
"""
    body = body[:start] + replacement + body[end:]
    body = _replace(body, "'quality_status',mra_artifact.quality_status);",
        "'quality_status',mra_artifact.quality_status,'version_status',mra_version.status,'knowledge_base_id',mra_library);")
    arguments = ('mra_actor bigint,mra_identity bigint,mra_factor bigint,mra_task bigint,'
        'mra_phase text,mra_expected text,mra_generation bigint,mra_deadline timestamptz')
    definition = ('CREATE FUNCTION public.mra_artifact_publication(' + arguments + ') RETURNS jsonb '
        "LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO pg_catalog, pg_temp SET TimeZone TO 'UTC' "
        'AS $artifact_publication$\n' + body + '\n$artifact_publication$;')
    return {'name': 'mra_artifact_publication', 'arguments': 'bigint,bigint,bigint,bigint,text,text,bigint,timestamptz',
        'body': body, 'definition': definition, 'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def artifact_publication_event_guard(*, review_role):
    spec = artifact_review_event_guard(review_role=review_role)
    body = _replace(spec['body'], "'ingestion_artifactreviewevent'", "'ingestion_artifactpublicationevent'")
    start = body.index('    IF NOT FOUND OR NEW.revision')
    end = body.index('    RETURN NEW;', start)
    body = body[:start] + """    IF NOT FOUND OR NEW.payload->>'schema_version' IS DISTINCT FROM 'artifact_publication/v1'
        OR NEW.payload->'artifact_id' IS DISTINCT FROM pg_catalog.to_jsonb(NEW.artifact_id)
        OR NEW.payload->'generation_id' IS DISTINCT FROM pg_catalog.to_jsonb(NEW.generation_id)
        OR NEW.sha256 IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(
            pg_catalog.convert_to(NEW.payload::text,'UTF8')),'hex') THEN
        RAISE EXCEPTION 'artifact_publication_event_invalid' USING ERRCODE='42501'; END IF;
""" + body[end:]
    definition = ('CREATE FUNCTION public.mra_artifact_publication_event_guard() RETURNS trigger '
        "LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path TO pg_catalog, pg_temp SET TimeZone TO 'UTC' "
        'AS $artifact_publication_event$\n' + body + '\n$artifact_publication_event$;')
    return {'name': 'mra_artifact_publication_event_guard', 'body': body, 'definition': definition,
        'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def artifact_publication_matches_function():
    parent = artifact_review_matches_function()
    body = _replace(parent['body'], 'DECLARE\n', """DECLARE
    mra_receipt public.ingestion_artifactpublicationevent%ROWTYPE;
    mra_library bigint; mra_project bigint;
""")
    body = _replace(body,
        "        OR mra_artifact.quality_status NOT IN ('approved','rejected')\n"
        "        OR mra_artifact.reviewed_by_id IS NULL OR mra_artifact.reviewed_at IS NULL THEN RETURN false; END IF;",
        "        OR mra_version.status IS DISTINCT FROM 'searchable'\n"
        "        OR mra_parse.status NOT IN ('done','review') OR mra_parse.sandbox_status<>'completed'\n"
        "        OR mra_parse.completed_at IS NULL\n"
        "        OR NOT (mra_parse.status='done' AND mra_artifact.quality_status IN ('ready','approved')\n"
        "            OR mra_parse.status='review' AND mra_artifact.quality_status='approved')\n"
        "        THEN RETURN false; END IF;")
    body = _replace(body, '    RETURN mra_revision>0;', f"""    SELECT d.knowledge_base_id,k.project_id INTO mra_library,mra_project
        FROM public.documents_document d JOIN public.knowledge_bases_knowledgebase k ON k.id=d.knowledge_base_id
        WHERE d.id=mra_version.document_id AND k.published;
    IF NOT FOUND OR EXISTS(SELECT 1 FROM public.documents_documentdeletion WHERE version_id=mra_version.id)
        OR EXISTS(SELECT 1 FROM public.ingestion_contentchunk
            WHERE parse_artifact_id=mra_artifact.id AND NOT is_current) THEN RETURN false; END IF;
    SELECT * INTO mra_receipt FROM public.{ARTIFACT_PUBLICATION_TABLE} WHERE artifact_id=mra_artifact.id;
    IF NOT FOUND OR mra_receipt.sha256 IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(
            pg_catalog.convert_to(mra_receipt.payload::text,'UTF8')),'hex')
        OR mra_receipt.payload->>'schema_version' IS DISTINCT FROM 'artifact_publication/v1'
        OR mra_receipt.payload->'artifact_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_artifact.id)
        OR mra_receipt.payload->'version_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_version.id)
        OR mra_receipt.payload->'generation_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_receipt.generation_id)
        OR mra_receipt.payload->'knowledge_base_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_library)
        OR mra_receipt.payload->'project_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_project)
        OR mra_receipt.payload->>'immutable_sha256' IS DISTINCT FROM mra_immutable_sha256
        OR mra_receipt.payload->'review_revision' IS DISTINCT FROM pg_catalog.to_jsonb(mra_revision)
        OR NOT EXISTS(SELECT 1 FROM public.retrieval_indexgeneration
            WHERE id=mra_receipt.generation_id AND knowledge_base_id=mra_library
                AND status IN ('active','superseded')) THEN RETURN false; END IF;
    RETURN EXISTS(SELECT 1 FROM public.retrieval_indexgeneration g
        WHERE g.knowledge_base_id=mra_library AND g.status='active'
            AND g.build_finished_at IS NOT NULL AND g.published_at IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM public.ingestion_contentchunk c
                WHERE c.parse_artifact_id=mra_artifact.id AND NOT EXISTS(
                    SELECT 1 FROM public.retrieval_indexedchunk e WHERE e.generation_id=g.id AND e.chunk_id=c.id)));
""")
    definition = ('CREATE FUNCTION public.mra_artifact_publication_matches(mra_task bigint) RETURNS boolean '
        "LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO pg_catalog, pg_temp SET TimeZone TO 'UTC' "
        'AS $artifact_publication_matches$\n' + body + '\n$artifact_publication_matches$;')
    return {'name': 'mra_artifact_publication_matches', 'body': body, 'definition': definition,
        'arguments': 'bigint', 'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def artifact_publication_commit_guard(*, using='default'):
    reviewer, source = artifact_review_authority_sql(using=using)
    body = f"""DECLARE
    mra_actor bigint; mra_identity bigint; mra_factor bigint; mra_library bigint;
    mra_source bigint; mra_source_revision bigint; mra_receipt record; mra_parse record;
BEGIN
    IF TG_TABLE_SCHEMA IS DISTINCT FROM 'public' OR TG_TABLE_NAME IS DISTINCT FROM 'documents_documentversion'
        OR TG_OP IS DISTINCT FROM 'UPDATE' OR TG_LEVEL IS DISTINCT FROM 'ROW' OR TG_WHEN IS DISTINCT FROM 'AFTER'
        OR TG_NARGS<>0 THEN RAISE EXCEPTION 'artifact_publication_commit_context' USING ERRCODE='42501'; END IF;
    IF OLD.status<>'review' OR NEW.status<>'searchable' THEN RETURN NULL; END IF;
    SELECT t.id,t.source_actor_id,t.source_identity_revision INTO mra_parse
        FROM public.ingestion_parsetask t WHERE t.version_id=NEW.id AND t.sandbox_record ? 'native_product';
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT e.artifact_id,e.generation_id,e.payload,e.sha256 INTO mra_receipt
        FROM public.{ARTIFACT_PUBLICATION_TABLE} e JOIN public.ingestion_parseartifact a ON a.id=e.artifact_id
        JOIN public.retrieval_indexgeneration g ON g.id=e.generation_id
        WHERE a.task_id=mra_parse.id AND g.status='active'
            AND e.payload->'version_id'=pg_catalog.to_jsonb(NEW.id)
            AND e.payload->>'authenticated_until' IS NOT NULL
            AND (e.payload->>'authenticated_until')::timestamptz>pg_catalog.clock_timestamp();
    IF NOT FOUND OR mra_receipt.sha256 IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(
        pg_catalog.convert_to(mra_receipt.payload::text,'UTF8')),'hex') THEN
        RAISE EXCEPTION 'artifact_publication_commit_receipt_missing' USING ERRCODE='42501'; END IF;
    mra_actor:=(mra_receipt.payload->>'actor_id')::bigint;
    mra_identity:=(mra_receipt.payload->>'identity_revision')::bigint;
    mra_factor:=(mra_receipt.payload->>'mfa_revision')::bigint;
    mra_library:=(mra_receipt.payload->>'knowledge_base_id')::bigint;
    mra_source:=mra_parse.source_actor_id; mra_source_revision:=mra_parse.source_identity_revision;
    IF NOT EXISTS({reviewer}) OR NOT EXISTS({source}) THEN
        RAISE EXCEPTION 'artifact_publication_commit_authority_expired' USING ERRCODE='42501'; END IF;
    RETURN NULL;
END;"""
    definition = ('CREATE FUNCTION public.mra_artifact_publication_commit_guard() RETURNS trigger '
        "LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO pg_catalog, pg_temp SET TimeZone TO 'UTC' "
        'AS $artifact_publication_commit$\n' + body + '\n$artifact_publication_commit$;')
    return {'name': 'mra_artifact_publication_commit_guard', 'body': body, 'definition': definition,
        'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def artifact_publication_source_guard(parent, *, review_role):
    _identifier(review_role)
    if parent.get('name') != 'mra_deletion_source_write_guard':
        raise DatabaseRoleError('artifact_publication_source_guard_invalid')
    marker = "    IF TG_OP IS DISTINCT FROM 'UPDATE' THEN"
    branch = f"""    IF current_user='{review_role}' THEN
        IF TG_OP IS DISTINCT FROM 'UPDATE' OR TG_TABLE_SCHEMA IS DISTINCT FROM 'public'
            OR TG_TABLE_NAME IS DISTINCT FROM 'documents_documentversion' OR TG_WHEN IS DISTINCT FROM 'BEFORE'
            OR TG_LEVEL IS DISTINCT FROM 'ROW' OR TG_NARGS<>0 OR OLD.status IS DISTINCT FROM 'review'
            OR NEW.status IS DISTINCT FROM 'searchable'
            OR pg_catalog.to_jsonb(NEW)-'status' IS DISTINCT FROM pg_catalog.to_jsonb(OLD)-'status'
            OR EXISTS(SELECT 1 FROM public.documents_documentdeletion WHERE version_id=OLD.id)
            OR (SELECT count(*) FROM public.ingestion_parsetask WHERE version_id=OLD.id)<>1
            OR NOT EXISTS(SELECT 1 FROM public.ingestion_parsetask t
                JOIN public.ingestion_parseartifact a ON a.task_id=t.id WHERE t.version_id=OLD.id
                    AND t.sandbox_status='completed' AND t.completed_at IS NOT NULL
                    AND t.sandbox_record#>'{{native_product,artifact_id}}'=pg_catalog.to_jsonb(a.id)
                    AND a.source_sha256=OLD.sha256 AND (t.status='done' AND a.quality_status='ready'
                        AND a.reviewed_by_id IS NULL AND a.reviewed_at IS NULL AND a.review_notes=''
                        OR a.quality_status='approved' AND public.mra_artifact_review_matches(t.id))) THEN
            RAISE EXCEPTION 'artifact_publication_source_transition_denied' USING ERRCODE='42501'; END IF;
        RETURN NEW;
    END IF;
"""
    result = dict(parent)
    for field in ('body', 'definition'):
        result[field] = _replace(result[field], marker, branch + marker)
    result['sha256'] = hashlib.sha256(result['definition'].encode()).hexdigest()
    return result


def artifact_publication_extension_sql(*, runtime_role, owner_role, review_role, execution_role, using='default'):
    role, owner, runtime = (_identifier(value) for value in (review_role, owner_role, runtime_role))
    commands = (artifact_publication_function(review_role=review_role, using=using),)
    event_guard = artifact_publication_event_guard(review_role=review_role)
    commit_guard = artifact_publication_commit_guard(using=using)
    matcher = artifact_publication_matches_function()
    statements = [f'CREATE TABLE public.{ARTIFACT_PUBLICATION_TABLE} ('
        'artifact_id bigint PRIMARY KEY REFERENCES public.ingestion_parseartifact(id),'
        'generation_id bigint NOT NULL REFERENCES public.retrieval_indexgeneration(id),'
        "payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),"
        "sha256 text NOT NULL CHECK(sha256 ~ '^[0-9a-f]{64}$'));",
        f'ALTER TABLE public.{ARTIFACT_PUBLICATION_TABLE} OWNER TO {owner};',
        f'REVOKE ALL ON public.{ARTIFACT_PUBLICATION_TABLE} FROM PUBLIC,{runtime};',
        f'ALTER TABLE public.{ARTIFACT_PUBLICATION_TABLE} ENABLE ROW LEVEL SECURITY;',
        f'ALTER TABLE public.{ARTIFACT_PUBLICATION_TABLE} FORCE ROW LEVEL SECURITY;']
    schema_statements = list(statements)
    statements = []
    for spec, function_owner in (*[(spec, role) for spec in commands],
            (event_guard, owner), (commit_guard, role), (matcher, role)):
        signature = 'public.' + spec['name'] + '(' + spec.get('arguments', '') + ')'
        statements.extend((spec['definition'], f'ALTER FUNCTION {signature} OWNER TO {function_owner};',
            f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC,{runtime},{_identifier(execution_role)};'))
        if spec in commands:
            statements.append(f'GRANT EXECUTE ON FUNCTION {signature} TO {runtime};')
        elif spec is matcher:
            statements.append(f'GRANT EXECUTE ON FUNCTION {signature} TO {_identifier(execution_role)};')
    for name, events, level in (
            ('mra_artifact_publication_event_row', 'INSERT OR UPDATE OR DELETE', 'ROW'),
            ('mra_artifact_publication_event_truncate', 'TRUNCATE', 'STATEMENT')):
        statements.extend((f'CREATE TRIGGER {name} BEFORE {events} ON public.{ARTIFACT_PUBLICATION_TABLE} '
            f'FOR EACH {level} EXECUTE FUNCTION public.mra_artifact_publication_event_guard();',
            f'ALTER TABLE public.{ARTIFACT_PUBLICATION_TABLE} ENABLE ALWAYS TRIGGER {name};'))
    statements.extend(('CREATE CONSTRAINT TRIGGER mra_artifact_publication_commit AFTER UPDATE '
        'ON public.documents_documentversion DEFERRABLE INITIALLY DEFERRED FOR EACH ROW '
        'EXECUTE FUNCTION public.mra_artifact_publication_commit_guard();',
        'ALTER TABLE public.documents_documentversion ENABLE ALWAYS TRIGGER mra_artifact_publication_commit;'))
    return {'schema_statements': schema_statements, 'statements': statements,
        'commands': commands, 'event_guard': event_guard, 'commit_guard': commit_guard, 'matcher': matcher}
