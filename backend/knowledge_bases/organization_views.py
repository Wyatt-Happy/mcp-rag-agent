"""Scoped organization directory, member administration and project creation."""
from django.core.exceptions import PermissionDenied
from django.utils.decorators import method_decorator
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from rest_framework import viewsets
from rest_framework.response import Response
from .models import OrganizationMembership
from .organization_governance import create_project, set_organization_member, visible_organizations
from .services import Conflict, _active_expiry
from .views import KnowledgeBasePagination


@method_decorator(never_cache, name='dispatch')
class OrganizationViewSet(viewsets.ViewSet):
    def list(self, request):
        administrate = request.query_params.get('administrate', 'false')
        if administrate not in {'true', 'false'}:
            return Response({'detail': 'Invalid directory scope'}, status=400)
        paginator = KnowledgeBasePagination()
        page = paginator.paginate_queryset(visible_organizations(request.user,
            administrate=administrate == 'true'), request, view=self)
        results = [{'id': row.pk, 'name': row.name, 'policy_version': row.policy_version,
                    'can_manage': visible_organizations(request.user, administrate=True).filter(pk=row.pk).exists()}
                   for row in page]
        current_ids = set(visible_organizations(request.user).values_list('pk', flat=True))
        return paginator.get_paginated_response([row for row in results if row['id'] in current_ids])

    def members(self, request, pk=None, subject_id=None):
        if request.method == 'GET':
            organization = visible_organizations(request.user, administrate=True).filter(pk=pk).first()
            if organization is None:
                return Response({'detail': 'Permission denied'}, status=403)
            membership = OrganizationMembership.objects.filter(user_id=request.user.pk, organization=organization,
                role='security', denied=False).filter(_active_expiry()).first()
            if membership is None:
                return Response({'detail': 'Permission denied'}, status=403)
            paginator = KnowledgeBasePagination()
            page = paginator.paginate_queryset(OrganizationMembership.objects.filter(organization=organization)
                .select_related('user').order_by('user_id'), request, view=self)
            results = [{'subject_id': row.user_id, 'username': row.user.username, 'role': row.role,
                        'clearance': row.clearance, 'expires_at': row.expires_at, 'denied': row.denied,
                        'can_manage': row.user_id != request.user.pk and row.clearance <= membership.clearance}
                       for row in page]
            if not visible_organizations(request.user, administrate=True).filter(pk=pk).exists():
                return Response({'detail': 'Permission denied'}, status=403)
            response = paginator.get_paginated_response(results)
            response.data['policy_version'] = organization.policy_version
            return response
        allowed = {'subject_id', 'role', 'clearance', 'expected_version', 'expires_at', 'reason'} if request.method == 'POST' else {
            'expected_version', 'reason'}
        if not isinstance(request.data, dict) or request.data.keys() - allowed:
            return Response({'detail': 'Invalid organization member'}, status=400)
        payload = dict(request.data)
        if request.method == 'DELETE':
            payload.update(subject_id=subject_id, role='reader', clearance=0, denied=True)
        try:
            if payload.get('expires_at'):
                payload['expires_at'] = parse_datetime(payload['expires_at']) if isinstance(payload['expires_at'], str) else None
                if payload['expires_at'] is None:
                    raise ValueError('Invalid expiry')
            organization = set_organization_member(request.user, int(pk), **payload)
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid organization member'}, status=400)
        return Response({'policy_version': organization.policy_version})

    def projects(self, request, pk=None):
        allowed = {'name', 'security_level', 'manager_id', 'security_id', 'expected_version', 'allow_access_requests', 'reason'}
        if not isinstance(request.data, dict) or request.data.keys() - allowed:
            return Response({'detail': 'Invalid project creation'}, status=400)
        try:
            project = create_project(request.user, int(pk), **request.data)
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid project creation'}, status=400)
        return Response({'id': project.pk, 'name': project.name,
                         'organization_policy_version': project.organization.policy_version}, status=201)
