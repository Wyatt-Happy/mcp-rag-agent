from rest_framework import status, viewsets
from rest_framework.response import Response
from django.utils.dateparse import parse_date, parse_datetime
from django.db import DatabaseError
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from documents.evidence_preview import preview_locator
from documents.read_binding import bind_read_method
from django.utils import timezone

from .services import (StandardScopeIncomplete, search, search_fanout,
                       validate_standard_query_codes, _source_fingerprint,
                       _authorized_kb_ids, _fresh_search_candidates, _as_datetime)
from .embedding_pipeline import EmbeddingPipelineError
from .index_management import IndexConflict, index_status, rebuild_index


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
@never_cache
def index_configuration(request):
    try:
        if request.method == 'GET':
            library_id = int(request.query_params.get('knowledge_base_id', ''))
            result = index_status(request.user, library_id)
            return Response(result, status=503 if result.get('error') else 200)
        if not isinstance(request.data, dict) or set(request.data) != {'knowledge_base_id', 'expected_generation'}:
            raise ValueError('Invalid index request')
        succeeded, result = rebuild_index(request.user, request.data['knowledge_base_id'], request.data['expected_generation'])
        return Response(result, status=200 if succeeded else 503)
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    except IndexConflict:
        return Response({'detail': 'Index or embedding configuration changed; refresh before retrying'}, status=409)
    except (DatabaseError, EmbeddingPipelineError):
        return Response({'detail': 'Internal embedding pipeline unavailable'}, status=503)
    except (ValueError, TypeError):
        return Response({'detail': 'Invalid index request'}, status=400)


def _id_filter(params, singular, plural):
    raw = params.get(plural) or params.get(singular)
    if raw in {None, ''}:
        return None
    values = [int(item) for item in str(raw).split(',')]
    if not values or any(item < 1 for item in values):
        raise ValueError
    return values


class SearchViewSet(viewsets.ViewSet):
    @bind_read_method('read')
    def list(self, request):
        try:
            limit = int(request.query_params.get('limit', 20))
            if not 0 < limit <= 100:
                raise ValueError
            knowledge_base_ids = _id_filter(
                request.query_params, 'knowledge_base_id', 'knowledge_base_ids')
            project_ids = _id_filter(
                request.query_params, 'project_id', 'project_ids')
            applicable_project_ids = _id_filter(
                request.query_params, 'applicable_project_id',
                'applicable_project_ids')
            version_raw = request.query_params.get('version')
            version = int(version_raw) if version_raw not in {None, ''} else None
            if version is not None and version < 1:
                raise ValueError
            as_of_raw = request.query_params.get('as_of')
            as_of = None
            if as_of_raw:
                # Keep day precision for the service's business-midnight conversion;
                # explicit datetime offsets continue to identify their exact instant.
                as_of = parse_date(as_of_raw) or parse_datetime(as_of_raw)
                if as_of is None:
                    raise ValueError
            fusion_raw = request.query_params.get('fusion', '')
            if fusion_raw not in {'', '0', '1', 'true', 'false'}:
                raise ValueError
            fusion = fusion_raw in {'1', 'true'}
            region_code = request.query_params.get('region_code')
            purpose_code = request.query_params.get('purpose_code')
            validate_standard_query_codes(region_code, purpose_code)
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid search filters'},
                            status=status.HTTP_400_BAD_REQUEST)
        common = {
            'knowledge_base_ids': knowledge_base_ids,
            'project_ids': project_ids,
            'applicable_project_ids': applicable_project_ids,
            'standard_number': request.query_params.get('standard_number'),
            'equipment_tag': request.query_params.get('equipment_tag'),
            'discipline': request.query_params.get('discipline'),
            'content_category': request.query_params.get('content_category'),
            'as_of': as_of,
            'version': version,
            'region_code': region_code,
            'purpose_code': purpose_code,
        }
        diagnostics = None
        try:
            if fusion:
                diagnostics = search_fanout(
                    request.user, request.query_params.get('q', ''), limit, **common)
                results = diagnostics['results']
            else:
                results = search(request.user, request.query_params.get('q', ''), limit, **common)
        except StandardScopeIncomplete:
            return Response({'detail': 'Standard scope could not be completely verified',
                             'complete': False, 'error_code': 'standard_scope_incomplete'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except (DatabaseError, PermissionError, EmbeddingPipelineError, TimeoutError):
            return Response({'detail': 'Search authorization or service unavailable'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except ValueError:
            return Response({'detail': 'Invalid search filters'},
                            status=status.HTTP_400_BAD_REQUEST)
        fingerprints = {item.pk: _source_fingerprint(item) for item in results}
        response = {'results': [{
            'chunk_id': item.evidence_reference,
            'source_chunk_id': item.chunk_id,
            'version_id': item.version_id,
            'document_id': item.version.document_id,
            'document_name': item.version.document.name,
            'document_version': item.version.version,
            'text': item.text,
            'locator': preview_locator(item),
            'source_spans': item.source_spans,
            'section_path': item.section_path,
            'content_kind': item.content_kind,
            'table_data': item.table_data,
            'parse_artifact_id': item.parse_artifact_id,
            'parent_id': item.parent_id,
            'context_header': item.context_header,
            'score': getattr(item, 'retrieval_score', 0.0),
            **({'standard_context': item.standard_context} if hasattr(item, 'standard_context') else {}),
        } for item in results]}
        try:
            current = _fresh_search_candidates(request.user,
                _authorized_kb_ids(request.user, knowledge_base_ids, project_ids), fingerprints,
                version=version, filters={key: common[key] for key in
                    ('standard_number', 'equipment_tag', 'discipline', 'content_category')},
                as_of=_as_datetime(as_of if as_of is not None else timezone.localdate()),
                applicable_project_ids=applicable_project_ids, region_code=region_code, purpose_code=purpose_code)
            valid = {item.evidence_reference for item in results if item.pk in current
                and fingerprints[item.pk] == _source_fingerprint(current[item.pk])
                and getattr(item, 'standard_context', None) == getattr(current[item.pk], 'standard_context', None)}
            response['results'] = [row for row in response['results'] if row['chunk_id'] in valid]
        except (DatabaseError, PermissionError, ValueError, StandardScopeIncomplete, TimeoutError):
            return Response({'detail': 'Search source or authorization changed'}, status=503)
        if diagnostics is not None:
            response.update({
                'complete': diagnostics['complete'],
                'failed_branches': diagnostics['failed_branches'],
                'authorized_knowledge_base_ids': diagnostics[
                    'authorized_knowledge_base_ids'],
            })
        return Response(response)
