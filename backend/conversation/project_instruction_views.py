"""Strict independent instructions endpoint, preserving project metadata shape."""
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from .project_instructions import get_project_instructions, update_project_instructions
from .project_views import _body, _boundary, _parameters


@_boundary
@csrf_protect
@require_http_methods(['GET', 'PATCH'])
def project_instructions(request, pk):
    if request.method == 'GET':
        _parameters(request, set())
        if request.body:
            raise ValueError('Instructions do not accept a read body')
        return get_project_instructions(request.user, pk), 200
    body = _body(request, {'text', 'expected_revision'})
    return update_project_instructions(request.user, pk, **body), 200
