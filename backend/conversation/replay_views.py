from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .replay import Unreplayable, replay_manifest


@require_GET
def run_replay_endpoint(request, pk):
    if not getattr(request.user, 'is_authenticated', False):
        return JsonResponse({'detail': 'Authentication required'}, status=401)
    compare_to = request.GET.get('compare_to')
    try:
        if compare_to is not None:
            if len(compare_to) > 20 or not compare_to.isdecimal():
                raise ValueError('Invalid comparison id')
            compare_to = int(compare_to)
        payload = replay_manifest(request.user, pk, compare_to=compare_to)
    except PermissionError:
        return JsonResponse({'detail': 'Run not found'}, status=404)
    except Unreplayable as error:
        return JsonResponse({'run_id': pk, 'generation_replayable': False,
                             'reason': str(error)}, status=409)
    except ValueError:
        return JsonResponse({'detail': 'Invalid replay request'}, status=400)
    return JsonResponse(payload)
