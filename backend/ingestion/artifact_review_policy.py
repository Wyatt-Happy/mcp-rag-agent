"""Fixed human quality commands. This module emits source; it never installs it."""
import hashlib

from django.db.models import BigIntegerField
from django.db.models.expressions import RawSQL

from documents.rls_policy import READ_POLICY_COLUMNS, _compiled_query
from knowledge_bases.authorization_query import authorized_libraries
from operations.database_roles import DatabaseRoleError, _identifier


ARTIFACT_REVIEW_TABLE = 'ingestion_artifactreviewevent'
ARTIFACT_REVIEW_LIMIT = 1000
ARTIFACT_REVIEW_CHUNK_LIMIT = 4096
ARTIFACT_REVIEW_ARGUMENTS = 'bigint,bigint,bigint,bigint,boolean,text,text,timestamp with time zone'
ARTIFACT_REVIEW_FIELDS = ('quality_status', 'reviewed_by_id', 'reviewed_at', 'review_notes')
ARTIFACT_REVIEW_RESULT_FIELDS = frozenset((
    'artifact_id', 'task_id', 'version_id', 'object_key', 'sha256', 'size',
    'immutable_sha256', 'review_revision', 'quality_status',
))


def artifact_review_columns():
    from django.conf import settings
    from .models import ContentChunk, ParseArtifact, ParseTask
    columns = dict(READ_POLICY_COLUMNS)
    for model in (ContentChunk, ParseArtifact, ParseTask):
        columns[model._meta.db_table] = tuple(field.column for field in model._meta.local_fields)
    columns['documents_documentversion'] = (
        'id', 'document_id', 'status', 'object_key', 'sha256', 'size',
    )
    columns['documents_uploadsession'] = ('id', 'user_id', 'completed_version_id', 'status')
    columns['ingestion_parsesecuritycheck'] = ('id', 'version_id', 'source_sha256', 'status')
    columns['knowledge_bases_knowledgebase'] += ('policy_version',)
    columns[ARTIFACT_REVIEW_TABLE] = ('artifact_id', 'revision', 'payload', 'sha256')
    locks = {table: ('id',) for table in (
        'auth_user', 'identity_identitystate', 'identity_managedlocalidentity',
        'knowledge_bases_project', 'knowledge_bases_knowledgebase',
        'documents_document', 'documents_documentversion', 'ingestion_parsetask',
    )}
    contract = {'select': columns, 'update': {**locks,
        'ingestion_parseartifact': ('id', *ARTIFACT_REVIEW_FIELDS)},
        'insert': {ARTIFACT_REVIEW_TABLE: columns[ARTIFACT_REVIEW_TABLE]}}
    if getattr(settings, 'MCP_RAG_ARTIFACT_PUBLICATION_DATABASE_BINDING', None) is not None:
        from .artifact_publication_policy import ARTIFACT_PUBLICATION_TABLE, artifact_publication_columns
        additional = artifact_publication_columns()
        contract['select'].update(additional)
        contract['update']['documents_documentversion'] += ('status',)
        contract['insert'][ARTIFACT_PUBLICATION_TABLE] = additional[ARTIFACT_PUBLICATION_TABLE]
    return contract


def artifact_review_authority_sql(*, using='default'):
    dependencies = set()
    def compile_authority(subject, revision, action, factor=None):
        expression = lambda name: RawSQL(name, (), output_field=BigIntegerField())
        queryset = authorized_libraries(expression(subject), action,
            identity_revision=expression(revision),
            mfa_revision=expression(factor) if factor else None, require_managed=True)
        return _compiled_query(queryset.filter(pk=expression('mra_library')).values('pk'),
            schema='public', using=using, dependencies=dependencies).replace(
                'STATEMENT_TIMESTAMP()', 'pg_catalog.clock_timestamp()')
    reviewer = compile_authority('mra_actor', 'mra_identity', 'review', 'mra_factor')
    source = compile_authority('mra_source', 'mra_source_revision', 'upload')
    if dependencies - artifact_review_columns()['select'].keys():
        raise DatabaseRoleError('artifact_review_authority_dependency_missing')
    return reviewer, source


def artifact_review_history_sql():
    return f"""    SELECT count(*),COALESCE(max(revision),0) INTO mra_count,mra_revision
        FROM public.{ARTIFACT_REVIEW_TABLE} WHERE artifact_id=mra_artifact.id;
    IF mra_count<>mra_revision OR mra_count>{ARTIFACT_REVIEW_LIMIT} OR EXISTS(
        SELECT 1 FROM (SELECT revision,payload,sha256,
            lag(sha256,1,'') OVER(ORDER BY revision) AS prior
            FROM public.{ARTIFACT_REVIEW_TABLE} WHERE artifact_id=mra_artifact.id) history
        WHERE pg_catalog.jsonb_typeof(payload) IS DISTINCT FROM 'object'
            OR NOT payload ?& ARRAY['schema_version','artifact_id','revision','immutable_sha256',
                'previous_sha256','actor_id','identity_revision','mfa_revision','knowledge_base_id',
                'project_id','policy_version','decision']
            OR payload-ARRAY['schema_version','artifact_id','revision','immutable_sha256',
                'previous_sha256','actor_id','identity_revision','mfa_revision','knowledge_base_id',
                'project_id','policy_version','decision']<>'{{}}'::jsonb
            OR payload->>'schema_version' IS DISTINCT FROM 'artifact_review/v1'
            OR payload->'artifact_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_artifact.id)
            OR payload->'revision' IS DISTINCT FROM pg_catalog.to_jsonb(revision)
            OR payload->>'immutable_sha256' IS DISTINCT FROM mra_immutable_sha256
            OR payload->>'previous_sha256' IS DISTINCT FROM prior
            OR pg_catalog.jsonb_typeof(payload->'decision') IS DISTINCT FROM 'object'
            OR NOT (payload->'decision') ?& ARRAY['quality_status','reviewed_by_id','reviewed_at','notes_sha256']
            OR (payload->'decision')-ARRAY['quality_status','reviewed_by_id','reviewed_at','notes_sha256']<>'{{}}'::jsonb
            OR payload#>>'{{decision,quality_status}}' NOT IN ('approved','rejected')
            OR payload#>'{{decision,reviewed_by_id}}' IS DISTINCT FROM payload->'actor_id'
            OR pg_catalog.jsonb_typeof(payload#>'{{decision,reviewed_at}}') IS DISTINCT FROM 'string'
            OR COALESCE(payload#>>'{{decision,notes_sha256}}','') !~ '^[0-9a-f]{{64}}$'
            OR EXISTS(SELECT 1 FROM pg_catalog.unnest(ARRAY['actor_id','identity_revision','mfa_revision',
                'knowledge_base_id','project_id','policy_version']) fields(name)
                WHERE pg_catalog.jsonb_typeof(payload->name) IS DISTINCT FROM 'number'
                    OR (payload->>name) !~ '^[1-9][0-9]{{0,18}}$'
                    OR (payload->>name)::numeric>9223372036854775807)
            OR sha256 IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(
                pg_catalog.convert_to(payload::text,'UTF8')),'hex')) THEN
        RAISE EXCEPTION 'artifact_review_history_invalid' USING ERRCODE='42501'; END IF;
    mra_previous:='';
    IF mra_revision=0 THEN
        IF mra_artifact.reviewed_by_id IS NOT NULL OR mra_artifact.reviewed_at IS NOT NULL
            OR mra_artifact.review_notes<>'' OR mra_artifact.quality_status IS DISTINCT FROM
                CASE WHEN mra_parse.status='done' THEN 'ready' ELSE 'review' END THEN
            RAISE EXCEPTION 'artifact_review_initial_decision_invalid' USING ERRCODE='42501'; END IF;
    ELSE
        SELECT payload,sha256 INTO mra_latest,mra_previous FROM public.{ARTIFACT_REVIEW_TABLE}
            WHERE artifact_id=mra_artifact.id AND revision=mra_revision;
        IF mra_latest->'decision' IS DISTINCT FROM pg_catalog.jsonb_build_object(
            'quality_status',mra_artifact.quality_status,'reviewed_by_id',mra_artifact.reviewed_by_id,
            'reviewed_at',mra_artifact.reviewed_at,'notes_sha256',pg_catalog.encode(pg_catalog.sha256(
                pg_catalog.convert_to(mra_artifact.review_notes,'UTF8')),'hex'))
            OR mra_latest->'actor_id' IS DISTINCT FROM pg_catalog.to_jsonb(mra_artifact.reviewed_by_id)
            OR mra_artifact.quality_status NOT IN ('approved','rejected') THEN
            RAISE EXCEPTION 'artifact_review_current_decision_invalid' USING ERRCODE='42501'; END IF;
    END IF;
"""


def artifact_review_digest_sql():
    fields = ','.join("'" + field + "'" for field in ARTIFACT_REVIEW_FIELDS)
    # Cleanup has its own protected append-only history. Only those lifecycle
    # fields are excluded; original execution/product/quota bindings stay bound.
    return f"""    SELECT pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.jsonb_build_object(
        'task',(pg_catalog.to_jsonb(mra_parse)-ARRAY['updated_at','sandbox_record'])||
            pg_catalog.jsonb_build_object('sandbox_record',mra_parse.sandbox_record-'native_cleanup'),
        'artifact',pg_catalog.to_jsonb(mra_artifact)-ARRAY[{fields}],
        'source',pg_catalog.to_jsonb(mra_version)-'status','chunks',(
            SELECT pg_catalog.jsonb_agg(pg_catalog.to_jsonb(c)-'is_current' ORDER BY c.id)
            FROM public.ingestion_contentchunk c WHERE c.parse_artifact_id=mra_artifact.id))::text,'UTF8')),'hex')
        INTO mra_immutable_sha256;
"""


def artifact_review_function(*, review_role, using='default'):
    _identifier(review_role)
    if using != 'default':
        raise DatabaseRoleError('artifact_review_default_database_required')
    reviewer, source = artifact_review_authority_sql(using=using)
    body = f"""DECLARE
    mra_library bigint; mra_source bigint; mra_source_revision bigint;
    mra_candidate record; mra_parse public.ingestion_parsetask%ROWTYPE;
    mra_artifact public.ingestion_parseartifact%ROWTYPE; mra_version record;
    mra_immutable_sha256 text; mra_previous text; mra_latest jsonb; mra_payload jsonb;
    mra_revision bigint; mra_count bigint; mra_now timestamptz; mra_quality text;
    mra_responsibles bigint[]; mra_fresh_responsibles bigint[];
BEGIN
    IF current_user IS DISTINCT FROM '{review_role}'
        OR pg_catalog.current_setting('transaction_isolation') IS DISTINCT FROM 'read committed'
        OR pg_catalog.current_setting('transaction_read_only') IS DISTINCT FROM 'off'
        OR pg_catalog.current_setting('row_security') IS DISTINCT FROM 'on'
        OR mra_actor IS NULL OR mra_actor<1 OR mra_identity IS NULL OR mra_identity<1
        OR mra_factor IS NULL OR mra_factor<1 OR mra_task IS NULL OR mra_task<1
        OR mra_deadline IS NULL OR mra_deadline<=pg_catalog.clock_timestamp()
        OR mra_deadline>pg_catalog.clock_timestamp()+interval '65 seconds'
        OR mra_notes IS NULL OR pg_catalog.length(mra_notes)>500
        OR (mra_expected IS NULL AND (mra_approved IS NOT NULL OR mra_notes<>''))
        OR (mra_expected IS NOT NULL AND (mra_expected !~ '^[0-9a-f]{{64}}$' OR mra_approved IS NULL)) THEN
        RAISE EXCEPTION 'artifact_review_context_invalid' USING ERRCODE='42501'; END IF;
    SELECT t.version_id,t.source_actor_id,t.source_identity_revision,d.id AS document_id,
        d.knowledge_base_id,k.project_id INTO mra_candidate
        FROM public.ingestion_parsetask t JOIN public.documents_documentversion v ON v.id=t.version_id
        JOIN public.documents_document d ON d.id=v.document_id
        JOIN public.knowledge_bases_knowledgebase k ON k.id=d.knowledge_base_id WHERE t.id=mra_task;
    IF NOT FOUND OR mra_candidate.source_actor_id IS NULL OR mra_candidate.source_identity_revision IS NULL THEN
        RAISE EXCEPTION 'artifact_review_not_found' USING ERRCODE='42501'; END IF;
    mra_library:=mra_candidate.knowledge_base_id;
    mra_source:=mra_candidate.source_actor_id; mra_source_revision:=mra_candidate.source_identity_revision;
    SELECT ARRAY(SELECT responsible_id FROM public.identity_managedlocalidentity
        WHERE user_id IN (mra_actor,mra_source) ORDER BY user_id) INTO mra_responsibles;
    PERFORM id FROM public.auth_user WHERE id=ANY(mra_responsibles||ARRAY[mra_actor,mra_source])
        ORDER BY id FOR NO KEY UPDATE;
    PERFORM id FROM public.identity_identitystate WHERE user_id IN (mra_actor,mra_source)
        ORDER BY user_id FOR UPDATE;
    PERFORM id FROM public.identity_managedlocalidentity WHERE user_id IN (mra_actor,mra_source)
        ORDER BY user_id FOR UPDATE;
    SELECT ARRAY(SELECT responsible_id FROM public.identity_managedlocalidentity
        WHERE user_id IN (mra_actor,mra_source) ORDER BY user_id) INTO mra_fresh_responsibles;
    IF mra_fresh_responsibles IS DISTINCT FROM mra_responsibles THEN
        RAISE EXCEPTION 'artifact_review_identity_changed' USING ERRCODE='42501'; END IF;
    PERFORM id FROM public.knowledge_bases_project WHERE id=mra_candidate.project_id FOR UPDATE;
    PERFORM id FROM public.knowledge_bases_knowledgebase WHERE id=mra_library FOR UPDATE;
    PERFORM id FROM public.documents_document WHERE id=mra_candidate.document_id FOR UPDATE;
    SELECT v.id,v.document_id,v.status,v.object_key,v.sha256,v.size INTO mra_version
        FROM public.documents_documentversion v WHERE v.id=mra_candidate.version_id FOR UPDATE;
    SELECT t.* INTO mra_parse FROM public.ingestion_parsetask t WHERE t.id=mra_task FOR UPDATE;
    SELECT a.* INTO mra_artifact FROM public.ingestion_parseartifact a WHERE a.task_id=mra_task FOR UPDATE;
    IF NOT FOUND OR mra_actor=mra_source
        OR mra_parse.source_actor_id IS DISTINCT FROM mra_source
        OR mra_parse.source_identity_revision IS DISTINCT FROM mra_source_revision
        OR mra_parse.version_id IS DISTINCT FROM mra_version.id
        OR mra_version.document_id IS DISTINCT FROM mra_candidate.document_id
        OR mra_version.status IS DISTINCT FROM 'review'
        OR NOT EXISTS(SELECT 1 FROM public.documents_document d
            JOIN public.knowledge_bases_knowledgebase k ON k.id=d.knowledge_base_id
            WHERE d.id=mra_version.document_id AND d.knowledge_base_id=mra_library
                AND k.project_id=mra_candidate.project_id AND d.created_by_id<>mra_actor)
        OR EXISTS(SELECT 1 FROM public.documents_uploadsession
            WHERE completed_version_id=mra_version.id AND user_id=mra_actor)
        OR EXISTS(SELECT 1 FROM public.documents_documentdeletion WHERE version_id=mra_version.id)
        OR NOT EXISTS({reviewer}) OR NOT EXISTS({source}) THEN
        RAISE EXCEPTION 'artifact_review_not_found' USING ERRCODE='42501'; END IF;
    IF mra_parse.status NOT IN ('done','review') OR mra_parse.sandbox_status IS DISTINCT FROM 'completed'
        OR mra_parse.completed_at IS NULL OR mra_parse.completed_at>pg_catalog.clock_timestamp()
        OR mra_parse.parser IS DISTINCT FROM 'text' OR mra_parse.generation<>1 OR mra_parse.attempt<>1
        OR mra_parse.error_code<>'' OR mra_artifact.source_sha256 IS DISTINCT FROM mra_version.sha256
        OR mra_artifact.parser_version IS DISTINCT FROM 'native-text-source-v1' OR mra_artifact.render_version<>''
        OR mra_artifact.created_at IS DISTINCT FROM mra_parse.completed_at
        OR mra_parse.sandbox_record#>>'{{native_product,schema_version}}' IS DISTINCT FROM 'native_text_submission/v1'
        OR mra_parse.sandbox_record#>'{{native_product,artifact_id}}' IS DISTINCT FROM pg_catalog.to_jsonb(mra_artifact.id)
        OR mra_parse.sandbox_record#>'{{native_product,completed_at}}' IS DISTINCT FROM pg_catalog.to_jsonb(mra_parse.completed_at)
        OR mra_parse.sandbox_record#>'{{native_product,execution_id}}' IS DISTINCT FROM
            mra_parse.sandbox_record#>'{{native_execution,execution_id}}'
        OR mra_artifact.processing_record#>'{{execution_boundary,execution_id}}' IS DISTINCT FROM
            mra_parse.sandbox_record#>'{{native_execution,execution_id}}'
        OR mra_artifact.processing_record#>'{{execution_boundary,whole_scope_stopped}}' IS DISTINCT FROM 'true'::jsonb
        OR mra_artifact.processing_record#>'{{execution_boundary,direct_launcher_reaped}}' IS DISTINCT FROM 'true'::jsonb
        OR EXISTS(SELECT 1 FROM public.ingestion_parsetask WHERE version_id=mra_version.id AND id<>mra_task)
        OR NOT EXISTS(SELECT 1 FROM public.ingestion_parsesecuritycheck
            WHERE version_id=mra_version.id AND source_sha256=mra_version.sha256 AND status='passed') THEN
        RAISE EXCEPTION 'artifact_review_product_invalid' USING ERRCODE='42501'; END IF;
    IF mra_approved IS TRUE AND mra_artifact.processing_record ? 'incomplete_pages'
        AND mra_artifact.processing_record->'incomplete_pages' IS DISTINCT FROM '[]'::jsonb THEN
        RAISE EXCEPTION 'artifact_review_incomplete' USING ERRCODE='42501'; END IF;
    SELECT count(*) INTO mra_count FROM public.ingestion_contentchunk WHERE version_id=mra_version.id;
    IF mra_count NOT BETWEEN 0 AND {ARTIFACT_REVIEW_CHUNK_LIMIT}
        OR mra_count=0 AND mra_approved IS TRUE
        OR mra_parse.sandbox_record#>'{{native_product,chunk_count}}' IS DISTINCT FROM pg_catalog.to_jsonb(mra_count)
        OR EXISTS(SELECT 1 FROM public.ingestion_contentchunk
            WHERE version_id=mra_version.id AND parse_artifact_id IS DISTINCT FROM mra_artifact.id)
        OR EXISTS(SELECT 1 FROM public.ingestion_contentchunk
            WHERE parse_artifact_id=mra_artifact.id AND (version_id<>mra_version.id
                OR parser_version<>mra_artifact.parser_version)) THEN
        RAISE EXCEPTION 'artifact_review_chunks_invalid' USING ERRCODE='42501'; END IF;
{artifact_review_digest_sql()}
{artifact_review_history_sql()}
    IF mra_expected IS NOT NULL THEN
        IF mra_expected IS DISTINCT FROM mra_immutable_sha256 THEN
            RAISE EXCEPTION 'artifact_review_source_changed' USING ERRCODE='42501'; END IF;
        mra_quality:=CASE WHEN mra_approved THEN 'approved' ELSE 'rejected' END;
        IF (mra_artifact.quality_status=mra_quality AND mra_artifact.reviewed_by_id=mra_actor
            AND mra_artifact.review_notes=mra_notes AND mra_latest->'identity_revision'=pg_catalog.to_jsonb(mra_identity)
            AND mra_latest->'mfa_revision'=pg_catalog.to_jsonb(mra_factor)) IS NOT TRUE THEN
            IF mra_revision>={ARTIFACT_REVIEW_LIMIT} THEN
                RAISE EXCEPTION 'artifact_review_history_limit' USING ERRCODE='42501'; END IF;
            mra_now:=pg_catalog.clock_timestamp(); mra_revision:=mra_revision+1;
            mra_payload:=pg_catalog.jsonb_build_object('schema_version','artifact_review/v1',
                'artifact_id',mra_artifact.id,'revision',mra_revision,'immutable_sha256',mra_immutable_sha256,
                'previous_sha256',mra_previous,'actor_id',mra_actor,'identity_revision',mra_identity,
                'mfa_revision',mra_factor,'knowledge_base_id',mra_library,'project_id',mra_candidate.project_id,
                'policy_version',(SELECT policy_version FROM public.knowledge_bases_knowledgebase WHERE id=mra_library),
                'decision',pg_catalog.jsonb_build_object('quality_status',mra_quality,
                    'reviewed_by_id',mra_actor,'reviewed_at',mra_now,'notes_sha256',pg_catalog.encode(
                        pg_catalog.sha256(pg_catalog.convert_to(mra_notes,'UTF8')),'hex')));
            INSERT INTO public.{ARTIFACT_REVIEW_TABLE}(artifact_id,revision,payload,sha256)
                VALUES(mra_artifact.id,mra_revision,mra_payload,pg_catalog.encode(pg_catalog.sha256(
                    pg_catalog.convert_to(mra_payload::text,'UTF8')),'hex'));
            UPDATE public.ingestion_parseartifact SET quality_status=mra_quality,reviewed_by_id=mra_actor,
                reviewed_at=mra_now,review_notes=mra_notes WHERE id=mra_artifact.id;
            mra_artifact.quality_status:=mra_quality;
        END IF;
    END IF;
    IF mra_deadline<=pg_catalog.clock_timestamp() OR NOT EXISTS({reviewer}) OR NOT EXISTS({source}) THEN
        RAISE EXCEPTION 'artifact_review_authority_expired' USING ERRCODE='42501'; END IF;
    RETURN pg_catalog.jsonb_build_object('artifact_id',mra_artifact.id,'task_id',mra_task,
        'version_id',mra_version.id,'object_key',mra_version.object_key,'sha256',mra_version.sha256,
        'size',mra_version.size,'immutable_sha256',mra_immutable_sha256,'review_revision',mra_revision,
        'quality_status',mra_artifact.quality_status);
END;"""
    arguments = ('mra_actor bigint,mra_identity bigint,mra_factor bigint,mra_task bigint,'
        'mra_approved boolean,mra_notes text,mra_expected text,mra_deadline timestamptz')
    definition = ('CREATE FUNCTION public.mra_artifact_review(' + arguments + ') RETURNS jsonb '
        "LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO pg_catalog, pg_temp SET TimeZone TO 'UTC' "
        'AS $artifact_review$\n' + body + '\n$artifact_review$;')
    return {'name': 'mra_artifact_review', 'body': body, 'definition': definition,
        'arguments': ARTIFACT_REVIEW_ARGUMENTS, 'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def artifact_review_matches_function():
    body = f"""DECLARE
    mra_parse public.ingestion_parsetask%ROWTYPE; mra_artifact public.ingestion_parseartifact%ROWTYPE;
    mra_version record; mra_revision bigint; mra_count bigint; mra_latest jsonb;
    mra_previous text; mra_immutable_sha256 text;
BEGIN
    SELECT t.* INTO mra_parse FROM public.ingestion_parsetask t WHERE t.id=mra_task;
    IF NOT FOUND THEN RETURN false; END IF;
    SELECT a.* INTO mra_artifact FROM public.ingestion_parseartifact a WHERE a.task_id=mra_task;
    IF NOT FOUND THEN RETURN false; END IF;
    SELECT v.id,v.document_id,v.status,v.object_key,v.sha256,v.size INTO mra_version
        FROM public.documents_documentversion v WHERE v.id=mra_parse.version_id;
    IF NOT FOUND OR mra_artifact.source_sha256 IS DISTINCT FROM mra_version.sha256
        OR mra_parse.sandbox_record#>'{{native_product,artifact_id}}' IS DISTINCT FROM pg_catalog.to_jsonb(mra_artifact.id)
        OR mra_artifact.quality_status NOT IN ('approved','rejected')
        OR mra_artifact.reviewed_by_id IS NULL OR mra_artifact.reviewed_at IS NULL THEN RETURN false; END IF;
    SELECT count(*) INTO mra_count FROM public.ingestion_contentchunk WHERE parse_artifact_id=mra_artifact.id;
    IF mra_count NOT BETWEEN 0 AND {ARTIFACT_REVIEW_CHUNK_LIMIT}
        OR mra_count=0 AND mra_artifact.quality_status IS DISTINCT FROM 'rejected' THEN RETURN false; END IF;
{artifact_review_digest_sql()}
{artifact_review_history_sql()}
    RETURN mra_revision>0;
EXCEPTION WHEN SQLSTATE '42501' THEN RETURN false;
END;"""
    definition = ('CREATE FUNCTION public.mra_artifact_review_matches(mra_task bigint) RETURNS boolean '
        "LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path TO pg_catalog, pg_temp SET TimeZone TO 'UTC' "
        'AS $artifact_review_matches$\n' + body + '\n$artifact_review_matches$;')
    return {'name': 'mra_artifact_review_matches', 'body': body, 'definition': definition,
        'arguments': 'bigint', 'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def artifact_review_event_guard(*, review_role):
    _identifier(review_role)
    body = f"""BEGIN
    IF TG_TABLE_SCHEMA IS DISTINCT FROM 'public' OR TG_TABLE_NAME IS DISTINCT FROM '{ARTIFACT_REVIEW_TABLE}'
        OR TG_WHEN IS DISTINCT FROM 'BEFORE' OR TG_LEVEL IS DISTINCT FROM 'ROW' OR TG_NARGS<>0
        OR TG_OP IS DISTINCT FROM 'INSERT' OR current_user IS DISTINCT FROM '{review_role}' THEN
        RAISE EXCEPTION 'artifact_review_event_immutable' USING ERRCODE='42501'; END IF;
    PERFORM id FROM public.ingestion_parseartifact WHERE id=NEW.artifact_id FOR UPDATE;
    IF NOT FOUND OR NEW.revision IS DISTINCT FROM (SELECT COALESCE(max(revision),0)+1
        FROM public.{ARTIFACT_REVIEW_TABLE} WHERE artifact_id=NEW.artifact_id)
        OR NEW.payload->'artifact_id' IS DISTINCT FROM pg_catalog.to_jsonb(NEW.artifact_id)
        OR NEW.payload->'revision' IS DISTINCT FROM pg_catalog.to_jsonb(NEW.revision)
        OR NEW.payload->>'previous_sha256' IS DISTINCT FROM COALESCE((
            SELECT sha256 FROM public.{ARTIFACT_REVIEW_TABLE} WHERE artifact_id=NEW.artifact_id
                ORDER BY revision DESC LIMIT 1),'')
        OR NEW.sha256 IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(
            pg_catalog.convert_to(NEW.payload::text,'UTF8')),'hex') THEN
        RAISE EXCEPTION 'artifact_review_event_invalid' USING ERRCODE='42501'; END IF;
    RETURN NEW;
END;"""
    definition = ('CREATE FUNCTION public.mra_artifact_review_event_guard() RETURNS trigger '
        "LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path TO pg_catalog, pg_temp SET TimeZone TO 'UTC' "
        'AS $artifact_review_event$\n' + body + '\n$artifact_review_event$;')
    return {'name': 'mra_artifact_review_event_guard', 'body': body, 'definition': definition,
        'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def artifact_review_plan(*, runtime_role, owner_role, review_role, execution_role, database_name, using='default'):
    from django.conf import settings
    binding = dict(runtime_role=runtime_role, owner_role=owner_role,
        review_role=review_role, execution_role=execution_role, database_name=database_name)
    for value in binding.values():
        _identifier(value)
    if using != 'default' or len({runtime_role, owner_role, review_role, execution_role}) != 4:
        raise DatabaseRoleError('artifact_review_binding_invalid')
    role, runtime, owner, database = (_identifier(binding[name]) for name in (
        'review_role', 'runtime_role', 'owner_role', 'database_name'))
    command = artifact_review_function(review_role=review_role, using=using)
    matcher = artifact_review_matches_function()
    guard = artifact_review_event_guard(review_role=review_role)
    columns = artifact_review_columns()
    publication = None
    if getattr(settings, 'MCP_RAG_ARTIFACT_PUBLICATION_DATABASE_BINDING', None) is not None:
        if getattr(settings, 'MCP_RAG_ARTIFACT_PUBLICATION_DATABASE_BINDING') != binding:
            raise DatabaseRoleError('artifact_publication_binding_invalid')
        from .artifact_publication_policy import artifact_publication_extension_sql
        publication = artifact_publication_extension_sql(runtime_role=runtime_role,
            owner_role=owner_role, review_role=review_role, execution_role=execution_role, using=using)
    statements = ['BEGIN;',
        f'CREATE ROLE {role} NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;',
        f'REVOKE CREATE,TEMPORARY ON DATABASE {database} FROM {role};',
        f'GRANT USAGE ON SCHEMA public TO {role};',
        f'CREATE TABLE public.{ARTIFACT_REVIEW_TABLE} ('
        'artifact_id bigint NOT NULL,revision bigint NOT NULL,payload jsonb NOT NULL,sha256 text NOT NULL,'
        'CONSTRAINT mra_artifact_review_pk PRIMARY KEY(artifact_id,revision),'
        'CONSTRAINT mra_artifact_review_fk FOREIGN KEY(artifact_id) REFERENCES public.ingestion_parseartifact(id),'
        f'CONSTRAINT mra_artifact_review_revision CHECK(revision BETWEEN 1 AND {ARTIFACT_REVIEW_LIMIT}),'
        "CONSTRAINT mra_artifact_review_payload CHECK(jsonb_typeof(payload)='object'),"
        "CONSTRAINT mra_artifact_review_hash CHECK(sha256 ~ '^[0-9a-f]{64}$'));",
        f'ALTER TABLE public.{ARTIFACT_REVIEW_TABLE} OWNER TO {owner};',
        f'REVOKE ALL ON public.{ARTIFACT_REVIEW_TABLE} FROM PUBLIC,{runtime};',
        f'ALTER TABLE public.{ARTIFACT_REVIEW_TABLE} ENABLE ROW LEVEL SECURITY;',
        f'ALTER TABLE public.{ARTIFACT_REVIEW_TABLE} FORCE ROW LEVEL SECURITY;']
    if publication:
        statements.extend(publication['schema_statements'])
    policies = []
    for privilege, tables in columns.items():
        for table, names in tables.items():
            target = 'public.' + _identifier(table)
            statements.append(f'GRANT {privilege.upper()} ({",".join(_identifier(name) for name in names)}) '
                f'ON {target} TO {role};')
            name = 'mra_artifact_review_' + privilege
            clause = 'WITH CHECK (true)' if privilege == 'insert' else 'USING (true)'
            if privilege == 'update':
                clause += ' WITH CHECK (true)'
            statement = f'CREATE POLICY {name} ON {target} FOR {privilege.upper()} TO {role} {clause};'
            statements.append(statement)
            policies.append((table, name, {'select': 'r', 'insert': 'a', 'update': 'w'}[privilege],
                None if privilege == 'insert' else 'true', None if privilege == 'select' else 'true'))
    for spec, function_owner in ((command, role), (matcher, role), (guard, owner)):
        signature = 'public.' + spec['name'] + '(' + spec.get('arguments', '') + ')'
        statements.extend((spec['definition'], f'ALTER FUNCTION {signature} OWNER TO {function_owner};',
            f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC,{runtime},{_identifier(execution_role)};'))
        if spec is command:
            statements.append(f'GRANT EXECUTE ON FUNCTION {signature} TO {runtime};')
        elif spec is matcher:
            statements.append(f'GRANT EXECUTE ON FUNCTION {signature} TO {_identifier(execution_role)};')
    for name, events, level in (
            ('mra_artifact_review_event_row', 'INSERT OR UPDATE OR DELETE', 'ROW'),
            ('mra_artifact_review_event_truncate', 'TRUNCATE', 'STATEMENT')):
        statements.extend((f'CREATE TRIGGER {name} BEFORE {events} ON public.{ARTIFACT_REVIEW_TABLE} '
            f'FOR EACH {level} EXECUTE FUNCTION public.mra_artifact_review_event_guard();',
            f'ALTER TABLE public.{ARTIFACT_REVIEW_TABLE} ENABLE ALWAYS TRIGGER {name};'))
    if publication:
        statements.extend(publication['statements'])
    statements.append('COMMIT;')
    sql = '\n'.join(statements) + '\n'
    return {'binding': binding, 'statements': statements, 'sql': sql,
        'sha256': hashlib.sha256(sql.encode()).hexdigest(), 'command': command, 'matcher': matcher, 'guard': guard,
        'columns': columns, 'policies': policies, 'publication': publication,
        'installed': False, 'installation_allowed': False,
        'execution_enabled': False, 'production_eligible': False, 'feature_complete': False}


def combined_artifact_review_plan(parent, **binding):
    extension = artifact_review_plan(**binding)
    flags = ('installed', 'installation_allowed', 'execution_enabled', 'production_eligible')
    if (type(parent) is not dict or type(parent.get('statements')) is not list
            or parent['statements'][:1] != ['BEGIN;'] or parent['statements'][-1:] != ['COMMIT;']
            or parent['statements'].count('BEGIN;') != 1 or parent['statements'].count('COMMIT;') != 1
            or any(parent.get(flag) is not False for flag in flags)
            or any(parent.get('binding', {}).get(key) != binding[key] for key in (
                'runtime_role', 'owner_role', 'database_name', 'execution_role'))):
        raise DatabaseRoleError('artifact_review_parent_plan_invalid')
    statements = [*parent['statements'][:-1], *extension['statements'][1:]]
    sql = '\n'.join(statements) + '\n'
    return {**extension, 'inherited': parent, 'statements': statements, 'sql': sql,
        'sha256': hashlib.sha256(sql.encode()).hexdigest()}
