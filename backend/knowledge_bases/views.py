"""列表、详情和计数共享同一授权查询。"""
from django.utils.decorators import method_decorator
from django.db.models import Q
from django.db.models.functions import Now
from django.views.decorators.cache import never_cache
from rest_framework import serializers, viewsets
from rest_framework.response import Response
from rest_framework.pagination import PageNumberPagination

from .models import AccessGrant, AccessRequest, KnowledgeBase, Project, ProjectMembership, ProjectActionGrant
from .services import (
    Conflict,
    approve_access_request,
    can_decide_request,
    cancel_access_request,
    grant_access,
    reject_access_request,
    request_access,
    request_project_access,
    revoke_access,
    revoke_project_membership,
    set_action_grant,
    set_project_membership,
    visible_projects,
    visible_to,
    _project_decider,
    _ACTION_ROLES,
)
from django.core.exceptions import PermissionDenied
from .workspace_administration import (workflow_administrator, workflow_http_boundary,
    workspace_access_request_supported, workspace_workflows_enabled)


class KnowledgeBaseSerializer(serializers.ModelSerializer):
    organization = serializers.IntegerField(source='project.organization_id', read_only=True)

    class Meta:
        model = KnowledgeBase
        fields = ['id', 'name', 'project', 'organization', 'security_level', 'access_scope', 'policy_version']


class KnowledgeBasePagination(PageNumberPagination):
    page_size = 50


class ActionGrantInput(serializers.Serializer):
    subject_id = serializers.IntegerField(min_value=1)
    action = serializers.ChoiceField(choices=['download', 'export'])
    clearance = serializers.IntegerField(min_value=0, max_value=3)
    expected_version = serializers.IntegerField(min_value=1)
    enabled = serializers.BooleanField(default=True)
    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')


class ProjectAccessInput(serializers.Serializer):
    knowledge_base_id = serializers.IntegerField(min_value=1, required=False, allow_null=True, default=None)
    action = serializers.ChoiceField(choices=AccessRequest.Action.choices)
    requested_role = serializers.ChoiceField(choices=AccessGrant.Role.choices)
    clearance = serializers.IntegerField(min_value=0, max_value=3)
    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')


class ProjectMembershipInput(serializers.Serializer):
    subject_id = serializers.IntegerField(min_value=1)
    role = serializers.ChoiceField(choices=AccessGrant.Role.choices)
    clearance = serializers.IntegerField(min_value=0, max_value=3)
    actions = serializers.ListField(child=serializers.ChoiceField(choices=AccessRequest.Action.choices))
    expected_version = serializers.IntegerField(min_value=1)
    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    denied = serializers.BooleanField(default=False)
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')


class ProjectSerializer(serializers.ModelSerializer):
    can_manage_members = serializers.SerializerMethodField()
    can_manage_libraries = serializers.SerializerMethodField()

    def get_can_manage_members(self, project):
        return _project_decider(self.context['request'].user, project.pk)

    def get_can_manage_libraries(self, project):
        return any(visible_to(self.context['request'].user, action).filter(project=project).exists()
                   for action in ('manage', 'manage_acl'))

    class Meta:
        model = Project
        fields = ['id', 'name', 'organization', 'security_level', 'allow_access_requests', 'policy_version',
                  'can_manage_members', 'can_manage_libraries']


@method_decorator(never_cache, name='dispatch')
class ProjectViewSet(viewsets.ReadOnlyModelViewSet):
    """受管组织成员可见的项目目录和独立审批入口。"""
    serializer_class = ProjectSerializer
    pagination_class = KnowledgeBasePagination

    def get_queryset(self):
        return visible_projects(self.request.user)

    def intake_routing(self, request, pk=None):
        import json
        from identity.administration import current_administrator
        from rest_framework.exceptions import UnsupportedMediaType
        from . import intake_routing

        if current_administrator(request.user) is None:
            return Response({'detail': 'Permission denied'}, status=403)

        def unique_fields(pairs):
            values = {}
            for key, value in pairs:
                if key in values:
                    raise ValueError('Duplicate intake routing field')
                values[key] = value
            return values

        def invalid_constant(value):
            raise ValueError('Invalid intake routing number')

        try:
            if request.query_params:
                raise ValueError('Unexpected intake routing query')
            if request.method == 'GET':
                if request.body:
                    raise ValueError('Unexpected intake routing body')
                result = intake_routing.get_intake_routing(request.user, pk)
            else:
                if (request.content_type or '').split(';', 1)[0].lower() != 'application/json':
                    raise UnsupportedMediaType(request.content_type)
                data = json.loads(request.body.decode('utf-8'), object_pairs_hook=unique_fields,
                                  parse_constant=invalid_constant)
                if type(data) is not dict or set(data) != {'knowledge_base_id', 'expected_revision', 'reason'}:
                    raise ValueError('Invalid intake routing fields')
                result = intake_routing.set_intake_routing(request.user, pk, **data)
        except PermissionError:
            return Response({'detail': 'Permission denied'}, status=403)
        except NotImplementedError:
            return Response({'detail': 'Intake routing unavailable', 'code': 'intake_routing_unavailable'}, status=501)
        except Conflict:
            return Response({'detail': 'Intake routing changed', 'code': 'intake_routing_conflict'}, status=409)
        except LookupError:
            return Response({'detail': 'Project not found', 'code': 'intake_routing_not_found'}, status=404)
        except (ValueError, TypeError, RecursionError):
            return Response({'detail': 'Invalid intake routing', 'code': 'invalid_intake_routing'}, status=400)
        response = Response(result)
        response['Cache-Control'] = 'private, no-store'
        return response

    def libraries(self, request, pk=None, library_id=None):
        from .library_governance import create_project_library, update_library_governance
        if request.method == 'GET':
            project = visible_projects(request.user).filter(pk=pk).first()
            if project is None:
                return Response({'detail': 'Permission denied'}, status=403)
            ids = visible_to(request.user, 'manage').order_by().values('pk').union(
                visible_to(request.user, 'manage_acl').order_by().values('pk'))
            if (not _project_decider(request.user, int(pk))
                    and not KnowledgeBase.objects.filter(project=project, pk__in=ids).exists()):
                return Response({'detail': 'Permission denied'}, status=403)
            rows = self.paginate_queryset(KnowledgeBase.objects.filter(project_id=pk, pk__in=ids).order_by('pk'))
            results = [{'id': row.pk, 'name': row.name, 'security_level': row.security_level,
                        'access_scope': row.access_scope, 'published': row.published,
                        'policy_version': row.policy_version,
                        'can_manage': visible_to(request.user, 'manage').filter(pk=row.pk).exists(),
                        'can_manage_acl': visible_to(request.user, 'manage_acl').filter(pk=row.pk).exists()}
                       for row in rows]
            if not visible_projects(request.user).filter(pk=pk).exists():
                return Response({'detail': 'Permission denied'}, status=403)
            visible_ids = set(visible_to(request.user, 'manage').filter(project_id=pk).values_list('pk', flat=True)) | set(
                visible_to(request.user, 'manage_acl').filter(project_id=pk).values_list('pk', flat=True))
            results = [row for row in results if row['id'] in visible_ids]
            response = self.get_paginated_response(results)
            response.data['project_policy_version'] = project.policy_version
            return response
        allowed = {'name', 'security_level', 'expected_project_version', 'reason'} if library_id is None else {
            'name', 'security_level', 'published', 'access_scope', 'expected_project_version', 'expected_version', 'reason'}
        if not isinstance(request.data, dict) or request.data.keys() - allowed:
            return Response({'detail': 'Invalid library metadata'}, status=400)
        try:
            library = (create_project_library(request.user, int(pk), **request.data) if library_id is None
                       else update_library_governance(request.user, int(pk), library_id, **request.data))
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid library metadata'}, status=400)
        return Response({'id': library.pk, 'policy_version': library.policy_version,
                         'project_policy_version': library.project.policy_version},
                        status=201 if library_id is None else 200)

    def request_access(self, request, pk=None):
        data = ProjectAccessInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            application = request_project_access(request.user, int(pk), **data.validated_data)
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except ValueError:
            return Response({'detail': 'Invalid access request'}, status=400)
        return Response({'id': application.pk, 'status': application.status,
                         'policy_version': application.policy_version,
                         'project_policy_version': application.project_policy_version}, status=201)

    def membership(self, request, pk=None):
        data = ProjectMembershipInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            version = set_project_membership(request.user, int(pk), **data.validated_data)
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except ValueError:
            return Response({'detail': 'Invalid project membership'}, status=400)
        return Response({'policy_version': version})

    def members(self, request, pk=None):
        if not _project_decider(request.user, int(pk)):
            return Response({'detail': 'Permission denied'}, status=403)
        project = visible_projects(request.user).filter(pk=pk).first()
        if project is None:
            return Response({'detail': 'Permission denied'}, status=403)
        rows = self.paginate_queryset(ProjectMembership.objects.filter(project=project)
                                      .select_related('user').order_by('user_id'))
        grants = list(ProjectActionGrant.objects.filter(project=project,
            user_id__in=[row.user_id for row in rows]).order_by('action'))
        results = []
        for row in rows:
            actions = ([grant.action for grant in grants if grant.user_id == row.user_id]
                       if row.scoped_actions else [action for action, roles in _ACTION_ROLES.items()
                                                  if action != 'discover' and row.role in roles])
            high_risk = row.role in {'manager', 'security', 'operations'} or bool(
                set(actions) & {'manage', 'manage_acl', 'operate', 'export'})
            results.append({'subject_id': row.user_id, 'username': row.user.get_username(),
                'role': row.role, 'clearance': row.clearance, 'denied': row.denied,
                'expires_at': row.expires_at, 'actions': actions, 'scoped_actions': row.scoped_actions,
                'action_grants': [{'action': grant.action, 'expires_at': grant.expires_at,
                                  'clearance': grant.clearance} for grant in grants if grant.user_id == row.user_id],
                'can_manage': row.user_id != request.user.pk and _project_decider(request.user,
                    project.pk, high_risk=high_risk, clearance=row.clearance)})
        # Recheck scope before returning names after database reads.
        if not _project_decider(request.user, project.pk):
            return Response({'detail': 'Permission denied'}, status=403)
        response = self.get_paginated_response(results)
        response.data['policy_version'] = project.policy_version
        return response

    def revoke(self, request, pk=None, subject_id=None):
        try:
            version = revoke_project_membership(
                request.user, int(pk), int(subject_id), int(request.data['expected_version']),
                reason=request.data.get('reason', ''))
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid project membership'}, status=400)
        return Response({'policy_version': version})


@method_decorator(never_cache, name='dispatch')
@method_decorator(never_cache, name='dispatch')
class KnowledgeBaseViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = KnowledgeBaseSerializer
    pagination_class = KnowledgeBasePagination

    def members(self, request, pk=None, subject_id=None):
        from .library_governance import can_set_library_member, set_library_member
        if request.method != 'GET':
            allowed = {'subject_id', 'role', 'clearance', 'actions', 'expected_version',
                       'expected_project_version', 'expires_at', 'reason'}
            if not isinstance(request.data, dict) or request.data.keys() - allowed:
                return Response({'detail': 'Invalid library member'}, status=400)
            payload = dict(request.data)
            if request.method == 'DELETE':
                if payload.keys() - {'expected_version', 'expected_project_version', 'reason'}:
                    return Response({'detail': 'Invalid revocation'}, status=400)
                payload.update(subject_id=subject_id, role='reader', clearance=0, actions=[], denied=True)
            try:
                if payload.get('expires_at'):
                    from django.utils.dateparse import parse_datetime
                    payload['expires_at'] = (parse_datetime(payload['expires_at'])
                        if isinstance(payload['expires_at'], str) else None)
                    if payload['expires_at'] is None:
                        raise ValueError('Invalid expiry')
                library = set_library_member(request.user, int(pk), **payload)
            except PermissionDenied:
                return Response({'detail': 'Permission denied'}, status=403)
            except Conflict:
                return Response({'detail': 'Policy version changed'}, status=409)
            except (TypeError, ValueError):
                return Response({'detail': 'Invalid library member'}, status=400)
            return Response({'policy_version': library.policy_version,
                             'project_policy_version': library.project.policy_version})
        ids = visible_to(request.user, 'manage').order_by().values('pk').union(
            visible_to(request.user, 'manage_acl').order_by().values('pk'))
        library = KnowledgeBase.objects.filter(pk=pk, pk__in=ids).select_related('project').first()
        if library is None:
            return Response({'detail': 'Permission denied'}, status=403)
        rows = self.paginate_queryset(AccessGrant.objects.filter(knowledge_base=library)
            .select_related('user').order_by('user_id'))
        results = []
        from .models import ActionGrant
        for row in rows:
            grants = list(ActionGrant.objects.filter(knowledge_base=library, user_id=row.user_id).order_by('action'))
            actions = [grant.action for grant in grants] if row.scoped_actions else sorted({
                action for action, roles in _ACTION_ROLES.items()
                if action not in {'discover', 'download', 'export'} and row.role in roles
            } | {grant.action for grant in grants if grant.action in {'download', 'export'}})
            results.append({'subject_id': row.user_id, 'username': row.user.username, 'role': row.role,
                'clearance': row.clearance, 'expires_at': row.expires_at, 'denied': row.denied,
                'scoped_actions': row.scoped_actions, 'actions': [] if row.denied else actions,
                'action_grants': [{'action': grant.action, 'clearance': grant.clearance, 'expires_at': grant.expires_at}
                                  for grant in grants],
                'can_manage': can_set_library_member(request.user, library, row.user_id, row.role,
                    max([row.clearance] + [grant.clearance for grant in grants]), actions)})
        if not (visible_to(request.user, 'manage').filter(pk=pk).exists()
                or visible_to(request.user, 'manage_acl').filter(pk=pk).exists()):
            return Response({'detail': 'Permission denied'}, status=403)
        response = self.get_paginated_response(results)
        response.data.update(policy_version=library.policy_version, project_policy_version=library.project.policy_version)
        return response

    def action_grant(self, request, pk=None):
        data = ActionGrantInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            version = set_action_grant(request.user, int(pk), **data.validated_data)
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except ValueError:
            return Response({'detail': 'Invalid action grant'}, status=400)
        return Response({'policy_version': version})

    def get_queryset(self):
        return visible_to(self.request.user).select_related('project').order_by('pk')

    def create(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return Response({'detail': 'Authentication required'}, status=401)
        data = request.data
        if not isinstance(data, dict):
            return Response({'detail': 'Invalid grant'}, status=400)
        try:
            denied = data.get('denied', False)
            if isinstance(denied, str):
                if denied.lower() not in {'true', 'false'}:
                    raise ValueError('Invalid denied')
                denied = denied.lower() == 'true'
            elif type(denied) is not bool:
                raise ValueError('Invalid denied')
            expires_at = data.get('expires_at')
            if expires_at:
                from django.utils.dateparse import parse_datetime
                expires_at = parse_datetime(expires_at) if isinstance(expires_at, str) else None
                if expires_at is None:
                    raise ValueError('Invalid expires_at')
            version = grant_access(request.user, int(kwargs['pk']), int(data['subject_id']),
                data['role'], int(data['clearance']), int(data['expected_version']),
                expires_at=expires_at, denied=denied, reason=data.get('reason', ''))
            return Response({'policy_version': version}, status=200)
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid grant'}, status=400)
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)

    def revoke(self, request, pk=None, subject_id=None):
        try:
            version = revoke_access(request.user, int(pk), int(subject_id),
                                    int(request.data['expected_version']))
            return Response({'policy_version': version}, status=200)
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid revoke'}, status=400)

    def request_access(self, request, pk=None):
        try:
            data = request.data
            if not isinstance(data, dict):
                return Response({'detail': 'Invalid access request'}, status=400)
            expires_at = data.get('expires_at')
            if expires_at:
                from django.utils.dateparse import parse_datetime
                expires_at = parse_datetime(expires_at) if isinstance(expires_at, str) else None
                if expires_at is None:
                    raise ValueError('Invalid expires_at')
            application = request_access(
                request.user, int(data['project_id']), int(pk), data['action'],
                data['requested_role'], int(data.get('clearance', 0)), expires_at,
                data.get('reason', ''))
            return Response({'id': application.pk, 'status': application.status,
                             'policy_version': application.policy_version,
                             'reason': application.reason}, status=201)
        except PermissionDenied:
            return Response({'detail': 'Permission denied'}, status=403)
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid access request'}, status=400)


@method_decorator(never_cache, name='dispatch')
@method_decorator(workflow_http_boundary, name='dispatch')
class AccessRequestViewSet(viewsets.ViewSet):
    """申请人只能看到自己的申请；审批人按目标库授权重新鉴权。"""

    def list(self, request):
        submitted = request.query_params.get('view')
        if ('view' in request.query_params
                and (len(request.query_params.getlist('view')) != 1 or submitted != 'submitted')):
            return Response({'detail': 'Invalid access request view'}, status=400)
        submitted = submitted == 'submitted'
        # Requested access windows are authorization data, not a background
        # task.  Reconcile due pending rows before returning the applicant's
        # own list so an expired request cannot remain actionable in the UI.
        expired = AccessRequest.objects.filter(
            status=AccessRequest.Status.PENDING,
            expires_at__isnull=False,
            expires_at__lte=Now(),
        )
        workspace = workspace_workflows_enabled()
        administrator = workflow_administrator(request.user)
        if administrator is not None and not submitted:
            from documents.workspace import _audit
            _audit(administrator, 'manage_access_requests', target_type='access_requests')
        if submitted or (workspace and administrator is None):
            expired = expired.filter(user_id=request.user.pk)
        expired.update(
            status=AccessRequest.Status.EXPIRED,
            decided_at=Now(),
            decision_reason='Requested access window elapsed before approval',
        )
        queryset = AccessRequest.objects.select_related('knowledge_base', 'project')
        if submitted:
            queryset = queryset.filter(user_id=request.user.pk)
        elif workspace:
            if administrator is None:
                queryset = queryset.filter(user_id=request.user.pk)
        else:
            manageable = (visible_to(request.user, 'manage_acl').values('pk')
                          | visible_to(request.user, 'manage').values('pk'))
            projects = (visible_projects(request.user, 'manage_acl').values('pk')
                        | visible_projects(request.user, 'manage').values('pk'))
            queryset = queryset.filter(
                Q(user_id=request.user.pk)
                | Q(status=AccessRequest.Status.PENDING, join_project=False,
                    knowledge_base_id__in=manageable)
                | (Q(status=AccessRequest.Status.PENDING, join_project=True,
                     project_id__in=projects)
                   & (Q(knowledge_base__isnull=True) | Q(knowledge_base_id__in=manageable)))
            ).distinct()
        if 'knowledge_base_id' in request.query_params:
            try:
                library_id = int(request.query_params['knowledge_base_id'])
                if library_id < 1:
                    raise ValueError
            except (TypeError, ValueError):
                return Response({'detail': 'Invalid knowledge base'}, status=400)
            queryset = queryset.filter(knowledge_base_id=library_id)
        paginator = KnowledgeBasePagination()
        page = paginator.paginate_queryset(queryset.order_by('pk'), request, view=self)
        return paginator.get_paginated_response([
            {'id': item.pk, 'user_id': item.user_id,
             'project_id': item.project_id,
             'knowledge_base_id': item.knowledge_base_id,
             'policy_version': item.knowledge_base.policy_version if item.knowledge_base_id else item.project.policy_version,
             'request_policy_version': item.policy_version,
             'project_policy_version': item.project.policy_version,
             'request_project_policy_version': item.project_policy_version,
             'join_project': item.join_project,
             'action': item.action, 'requested_role': item.requested_role, 'clearance': item.clearance,
             'status': item.status, 'reason': item.reason,
             'expires_at': item.expires_at.isoformat() if item.expires_at else None,
             'can_approve': item.status == 'pending' and can_decide_request(request.user, item)
                 and (not workspace or workspace_access_request_supported(item)),
             'can_reject': item.status == 'pending' and can_decide_request(request.user, item),
             'can_cancel': item.status == 'pending' and item.user_id == request.user.pk}
            for item in page
        ])

    def approve(self, request, pk=None):
        try:
            expected = request.data['expected_version']
            if not workspace_workflows_enabled():
                expected = int(expected)
            item = approve_access_request(request.user, int(pk),
                                          expected,
                                          request.data.get('reason', ''),
                                          expected_project_version=request.data.get('expected_project_version'))
            return Response({'id': item.pk, 'status': item.status},
                            status=409 if item.status == AccessRequest.Status.EXPIRED else 200)
        except (PermissionError, AccessRequest.DoesNotExist):
            return Response({'detail': 'Not found'}, status=404)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid access request'}, status=400)

    def reject(self, request, pk=None):
        try:
            expected = request.data['expected_version']
            if not workspace_workflows_enabled():
                expected = int(expected)
            item = reject_access_request(
                request.user, int(pk), expected,
                request.data.get('reason', ''),
                expected_project_version=request.data.get('expected_project_version'),
            )
            return Response({'id': item.pk, 'status': item.status},
                            status=409 if item.status == AccessRequest.Status.EXPIRED else 200)
        except (PermissionError, AccessRequest.DoesNotExist):
            return Response({'detail': 'Not found'}, status=404)
        except Conflict:
            return Response({'detail': 'Policy version changed'}, status=409)
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid access request'}, status=400)

    def cancel(self, request, pk=None):
        try:
            item = cancel_access_request(
                request.user, int(pk), request.data.get('reason', ''))
            return Response({'id': item.pk, 'status': item.status},
                            status=409 if item.status == AccessRequest.Status.EXPIRED else 200)
        except (PermissionError, AccessRequest.DoesNotExist):
            return Response({'detail': 'Not found'}, status=404)
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid access request'}, status=400)
