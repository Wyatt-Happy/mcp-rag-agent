from django.conf import settings
from django.views.decorators.cache import never_cache
from rest_framework import status, viewsets
from rest_framework.decorators import api_view
from rest_framework.response import Response
from .candidates import guard_graph_governance
from .merge_workbench import merge_options

from .services import (
    find_entities,
    merge_entities,
    cached_personal_graph,
    review_alias,
    review_relation,
    revoke_merge,
    subgraph,
    workspace_directory,
)


def _integer(value):
    if type(value) is bool or not isinstance(value, (int, str)):
        raise ValueError('A positive integer is required')
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError('A positive integer is required') from None
    if parsed < 1 or (getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) and parsed >= 2**63):
        raise ValueError('A positive integer is required')
    return parsed


def _governance_response(user):
    try:
        guard_graph_governance(user)
    except NotImplementedError as error:
        return Response({'detail': str(error)}, status=503)
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    return None


class EntityViewSet(viewsets.ViewSet):
    def merge_options(self, request):
        refused = _governance_response(request.user)
        if refused is not None:
            return refused
        try:
            offset = request.query_params.get('offset', '0')
            if not offset.isascii() or not offset.isdecimal():
                raise ValueError('Invalid offset')
            return Response(merge_options(request.user,
                _integer(request.query_params.get('knowledge_base_id')), int(offset)))
        except NotImplementedError as error:
            return Response({'detail': str(error)}, status=503)
        except PermissionError:
            return Response({'detail': 'Not found'}, status=404)
        except ValueError:
            return Response({'detail': 'Invalid merge query'}, status=400)

    def list(self, request):
        entities = find_entities(request.user, request.query_params.get('q', ''))
        if 'knowledge_base_id' in request.query_params:
            try:
                entities = entities.filter(knowledge_base_id=_integer(request.query_params['knowledge_base_id']))
            except ValueError:
                return Response({'detail': 'Invalid knowledge base'}, status=400)
        entities = list(entities[:100])
        workspace = getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False)
        if workspace:
            # Re-read current aliases, names and browse scope after selecting
            # the bounded page, including when a source changes during a read.
            entities = workspace_directory(request.user, [entity.pk for entity in entities],
                                           request.query_params.get('q', ''))
        return Response({
            'results': [
                {
                    'id': entity.pk,
                    'type': entity.entity_type,
                    'name': entity.workspace_name if workspace else entity.canonical_name,
                    'redirect_to_id': None if workspace else entity.current_redirect_id,
                }
                for entity in entities
            ],
        })

    def retrieve(self, request, pk=None):
        try:
            entity_id = _integer(pk)
            hops = _integer(request.query_params.get('hops', 1))
            if hops not in (1, 2):
                raise ValueError('Only one or two hops are supported')
            library_id = request.query_params.get('knowledge_base_id')
            graph = subgraph(request.user, entity_id, hops,
                             knowledge_base_id=_integer(library_id) if library_id is not None else None,
                             relation_types=request.query_params.getlist('relation_type') or None)
        except ValueError as error:
            return Response({'detail': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'results': graph})

    def merge(self, request):
        refused = _governance_response(request.user)
        if refused is not None:
            return refused
        if not hasattr(request.data, 'get'):
            return Response({'detail': 'A JSON object is required'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            merge = merge_entities(
                request.user,
                _integer(request.data.get('source_id')),
                _integer(request.data.get('target_id')),
                _integer(request.data.get('evidence_id')),
            )
        except NotImplementedError as error:
            return Response({'detail': str(error)}, status=503)
        except PermissionError:
            return Response({'detail': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as error:
            return Response({'detail': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'id': merge.pk, 'status': merge.status})

    def revoke_merge(self, request, pk=None):
        refused = _governance_response(request.user)
        if refused is not None:
            return refused
        try:
            merge = revoke_merge(request.user, _integer(pk))
        except NotImplementedError as error:
            return Response({'detail': str(error)}, status=503)
        except PermissionError:
            return Response({'detail': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as error:
            return Response({'detail': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'id': merge.pk, 'status': merge.status})

    def review_alias(self, request, pk=None):
        return self._review(request, pk, review_alias)

    def review_relation(self, request, pk=None):
        return self._review(request, pk, review_relation)

    @staticmethod
    def _review(request, pk, service):
        refused = _governance_response(request.user)
        if refused is not None:
            return refused
        if not hasattr(request.data, 'get'):
            return Response({'detail': 'A JSON object is required'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            item = service(request.user, _integer(pk), request.data.get('decision'))
        except NotImplementedError as error:
            return Response({'detail': str(error)}, status=503)
        except PermissionError:
            return Response({'detail': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as error:
            return Response({'detail': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'id': item.pk, 'status': item.status})


@never_cache
@api_view(['GET'])
def personal_graph_view(request):
    # The workspace sidebar graph only; the legacy library views are unchanged.
    if not getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        return Response({'detail': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    return Response(cached_personal_graph(request.user))
