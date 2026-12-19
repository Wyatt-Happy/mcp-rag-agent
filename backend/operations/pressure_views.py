"""Admin view of resource protection and an audited immediate release of a hold."""
import json

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from documents.workspace_directory import _read_boundary
from identity.administration_views import require_workspace_administrator

from .models import ResourcePressure, ResourcePressureEvent
from .resource_pressure import ResourcePressureError, pressure_enabled, resume_resource_pressure


def _host(row, now):
    sample = row.sample if isinstance(row.sample, dict) else {}
    memory = sample.get('memory') if isinstance(sample.get('memory'), dict) else {}
    return {'host_id': row.host_id, 'hold_level': row.hold_level, 'revision': row.revision,
            'sample_ok': row.sample_ok, 'observed_at': row.observed_at.isoformat(),
            'sample_age_seconds': round((now - row.observed_at).total_seconds()),
            'low_since': row.low_since.isoformat() if row.low_since else None,
            'memory_available_bytes': memory.get('available_bytes'), 'memory_total_bytes': memory.get('total_bytes')}


def _event(event):
    details = event.details if isinstance(event.details, dict) else {}
    return {'at': event.created_at.isoformat(), 'host_id': event.pressure_id, 'action': event.action,
            'before': details.get('before'), 'after': details.get('after'),
            'automatic': bool(details.get('auto_resumed')),
            'administrator': bool(details.get('administrator_release')), 'reason': details.get('reason', '')}


@_read_boundary
@require_GET
def resource_pressure_status(request):
    require_workspace_administrator(request.user)
    now = timezone.now()
    # Only changes of the hold are shown; plain samples arrive every ten seconds.
    changes = [event for event in ResourcePressureEvent.objects.order_by('-pk')[:500]
               if event.action == 'resume' or (event.details or {}).get('before') != (event.details or {}).get('after')]
    return JsonResponse({'enabled': pressure_enabled(),
                         'hosts': [_host(row, now) for row in ResourcePressure.objects.order_by('host_id')],
                         'recent': [_event(event) for event in changes[:10]]})


@_read_boundary
@require_POST
def resource_pressure_release(request):
    administrator = require_workspace_administrator(request.user)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'detail': 'Invalid request'}, status=400)
    if not isinstance(body, dict) or not isinstance(body.get('reason'), str) or not body['reason'].strip():
        return JsonResponse({'detail': '请填写解除原因'}, status=400)
    try:
        pressure = resume_resource_pressure(administrator, body.get('host_id'), body.get('expected_revision'),
                                            body['reason'], require_evidence=False)
    except ResourcePressureError as error:
        status = 409 if str(error) == 'resource_pressure_changed' else 400
        return JsonResponse({'detail': str(error)}, status=status)
    return JsonResponse(_host(pressure, timezone.now()))
