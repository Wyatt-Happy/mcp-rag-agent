from django.db import connection
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET


_HEALTH_COMPONENTS = frozenset({
    'authorization', 'backup', 'certificate', 'database', 'disk', 'external_cost',
    'index', 'model', 'object_storage', 'parsing', 'queue', 'replication', 'recovery',
})


def aggregate_health(checks):
    if not isinstance(checks, dict) or not checks or not set(checks) <= _HEALTH_COMPONENTS:
        raise ValueError('Invalid health checks')
    result = {}
    for name, check in checks.items():
        try:
            status = check() if callable(check) else check
        except Exception:
            status = 'unavailable'
        result[name] = status if status in {'ok', 'degraded', 'unavailable'} else 'unavailable'
    return {'status': 'ok' if all(value == 'ok' for value in result.values()) else 'degraded',
            **result}


def _database_health():
    with connection.cursor() as cursor:
        cursor.execute('SELECT 1')
        cursor.fetchone()
    return 'ok'


@never_cache
@require_GET
def health(request):
    from .recovery_gate import recovery_locked
    result = aggregate_health({'database': _database_health})
    if recovery_locked():
        result.update(status='degraded', recovery='blocked')
    return JsonResponse(result, status=200 if result['status'] == 'ok' else 503)
