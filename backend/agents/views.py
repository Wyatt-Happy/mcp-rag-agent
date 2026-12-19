"""Private, session-authenticated entry points for the bounded evidence workflow."""
from django.conf import settings
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from knowledge_bases.services import visible_to
from .models import AgentRun
from .services import AgentConflict, cancel_run, _key
from .planner import PLANNER_WORKFLOW, PlannerError, create_model_plan_run, execute_model_plan, model_plan_status
from model_gateway.gateway import default_client
from .workflow import WORKFLOW, create_workflow, execute_workflow, workflow_status


@never_cache
@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def workflow_collection(request):
    if not settings.MCP_RAG_EVIDENCE_WORKFLOW_ENABLED:
        return Response({'enabled': False, 'results': []}) if request.method == 'GET' else Response(status=404)
    try:
        if request.method == 'POST':
            if (not isinstance(request.data, dict)
                    or not {'knowledge_base_id', 'query'} <= set(request.data)
                    or not set(request.data) <= {
                        'knowledge_base_id', 'query', 'standard_scope'}):
                raise ValueError
            run = create_workflow(request.user, request.data['knowledge_base_id'], query=request.data['query'],
                idempotency_key=request.headers.get('Idempotency-Key'),
                standard_scope=request.data.get('standard_scope'))
            return Response(workflow_status(request.user, run.pk), status=201)
        library_id = int(request.query_params.get('knowledge_base_id', ''))
        if not 0 < library_id < 2**63:
            raise ValueError
        if not visible_to(request.user, 'read').filter(pk=library_id).exists():
            raise PermissionError
        results = []
        for run_id in AgentRun.objects.filter(user=request.user, knowledge_base_id=library_id,
                workflow=WORKFLOW, content_retired_at__isnull=True).order_by('-pk').values_list('pk', flat=True)[:20]:
            try:
                result = workflow_status(request.user, run_id)
            except PermissionError:
                continue
            results.append({key: result[key] for key in ('id', 'knowledge_base_id', 'status', 'query')})
        if not visible_to(request.user, 'read').filter(pk=library_id).exists():
            raise PermissionError
        return Response({'enabled': True, 'results': results})
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    except AgentConflict:
        return Response({'detail': 'Workflow conflicts with current state'}, status=409)
    except (ValueError, TypeError, KeyError):
        return Response({'detail': 'Invalid workflow request'}, status=400)


@never_cache
@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def workflow_detail(request, pk):
    if not settings.MCP_RAG_EVIDENCE_WORKFLOW_ENABLED:
        return Response(status=404)
    try:
        current = workflow_status(request.user, pk)
        if request.method == 'GET':
            return Response(current)
        if not isinstance(request.data, dict) or set(request.data) != {'action'}:
            raise ValueError
        if request.data['action'] == 'execute':
            return Response(execute_workflow(request.user, pk))
        if request.data['action'] == 'cancel':
            cancel_run(pk, request.user)
            return Response(workflow_status(request.user, pk))
        raise ValueError
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    except (AgentConflict, ValueError):
        return Response({'detail': 'Workflow state changed'}, status=409)
    except Exception:
        # No transport/database details, credentials or tool bodies in public errors.
        return Response({'detail': 'Workflow could not complete; refresh its status'}, status=503)


@never_cache
@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def model_plan_collection(request):
    """Explicit opt-in model planning endpoint; disabled by default."""

    if not settings.MCP_RAG_AGENT_MODEL_PLANNER_ENABLED:
        return Response({'enabled': False}, status=404)
    try:
        if request.method == 'GET':
            key = _key(request.headers.get('Idempotency-Key'))
            run = AgentRun.objects.filter(user=request.user, workflow=PLANNER_WORKFLOW,
                                          idempotency_key=key).first()
            if run is None:
                raise PermissionError
            return Response(model_plan_status(request.user, run.pk))
        if (not isinstance(request.data, dict)
                or not {'knowledge_base_id', 'query'} <= set(request.data)
                or not set(request.data) <= {
                    'knowledge_base_id', 'query', 'max_steps', 'max_calls', 'max_tokens'}):
            raise ValueError
        run = create_model_plan_run(
            request.user, request.data['knowledge_base_id'], query=request.data['query'],
            idempotency_key=request.headers.get('Idempotency-Key'),
            max_steps=request.data.get('max_steps', 8),
            max_calls=request.data.get('max_calls', 8),
            max_tokens=request.data.get('max_tokens', 512))
        result = execute_model_plan(
            request.user, run.pk, expected_policy_version=run.policy_version,
            client=default_client())
        return Response(result, status=201)
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    except PlannerError as error:
        if str(error) == 'planner_model_unavailable':
            return Response({'detail': 'Planner model unavailable'}, status=503)
        if str(error) == 'planner_disabled':
            return Response({'enabled': False}, status=404)
        return Response({'detail': 'Planner request cannot complete'}, status=409)
    except (AgentConflict, ValueError, TypeError, KeyError):
        return Response({'detail': 'Invalid planner request'}, status=400)
    except Exception:
        return Response({'detail': 'Planner could not complete'}, status=503)


@never_cache
@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def model_plan_detail(request, pk):
    if not settings.MCP_RAG_AGENT_MODEL_PLANNER_ENABLED:
        return Response({'enabled': False}, status=404)
    try:
        current = model_plan_status(request.user, pk)
        if request.method == 'GET':
            return Response(current)
        if not isinstance(request.data, dict) or request.data != {'action': 'cancel'}:
            return Response({'detail': 'Invalid planner action'}, status=400)
        cancel_run(pk, request.user)
        return Response(model_plan_status(request.user, pk))
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    except (AgentConflict, ValueError):
        return Response({'detail': 'Planner state changed'}, status=409)
    except Exception:
        return Response({'detail': 'Planner status unavailable'}, status=503)
