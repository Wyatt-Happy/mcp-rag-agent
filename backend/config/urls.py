"""后端路由入口。"""
from django.conf import settings
from django.urls import include, path
from agents.views import model_plan_collection, model_plan_detail, workflow_collection, workflow_detail
from agents.business_skill_views import (business_skill_collection, business_skill_detail,
                                        business_skill_publish, business_skill_availability)
from identity import views
from identity.password_views import change_password
from identity import voluntary_mfa_views
from identity.notification_views import notification_collection, notification_detail
from identity.user_deletion_views import user_deletion
from identity.administration_views import management_users
from identity.group_creation_views import creation_capability, change_group_creation_capability
from identity.installation_views import status as installation_status, initialize as installation_initialize
from identity.user_creation_views import user_collection
from audit.workspace_views import management_logs
from operations.pressure_views import resource_pressure_release, resource_pressure_status
from retrieval.web_search_views import web_search_policy
from knowledge_bases.views import AccessRequestViewSet, KnowledgeBaseViewSet, ProjectViewSet
from knowledge_bases.organization_views import OrganizationViewSet
from documents.views import (UploadViewSet, document_list, version_preview, upload_policy,
                             intake_review_list, upload_assignment, cancel_upload_group_share)
from documents.downloads import download_version
from documents.exports import export_versions
from documents.content import version_content, version_parse_history
from documents.structure import version_structure
from documents.group_request_views import group_collection
from documents.workspace_directory import qa_candidate_collection
from documents.group_read_views import group_detail, group_memberships
from documents.group_member_removal_views import member_removal
from documents.upload_progress import upload_progress
from documents.group_share_views import group_files, group_share_candidates, group_creation_candidates
from documents.group_administration_views import management_groups, management_group_detail, management_group_members
from documents.file_assignment_views import (
    management_file_candidates, management_file_assignments,
    management_file_assignment_detail, management_group_file_assignment,
)
from documents.group_membership_views import invitation_collection, invitation_detail, membership_request
from documents.moderation_views import document_moderation
from documents.workspace_views import (conversation_preference, personal_file_state, group_file_collection,
    group_file_visibility, group_file_administrative_control, group_file_detail, private_deletion)
from documents.governance_views import version_governance, version_deletion, version_deletion_reapproval
from documents.standard_governance_views import (
    standard_governance_collection, standard_governance_decision,
    standard_adoption_collection, standard_adoption_decision,
)
from retrieval.views import SearchViewSet, index_configuration
from conversation.views import (
    conversation_list_endpoint,
    conversation_history_endpoint,
    create_run_endpoint,
    run_artifacts_endpoint,
    run_cancel_endpoint,
    run_clarification_answer_endpoint,
    run_status_endpoint,
    stream_answer,
)
from conversation.replay_views import run_replay_endpoint
from conversation.project_views import (
    project_collection, project_detail, project_conversations, conversation_project, conversation_scope,
)
from conversation.project_instruction_views import project_instructions
from model_gateway.views import configurations as model_configurations, activate as activate_model
from model_gateway.views import test_connection as test_model_connection
from model_gateway.views import available_chat, open_model, disable_model
from operations.views import health
from operations.backup_views import backup_configuration, backup_probe, backup_enabled
from operations.runtime import runtime_status
from operations.workspace_readiness import readiness as workspace_readiness
from reviews.views import ReviewViewSet
from reviews.feedback_views import feedback_collection, feedback_review
from ingestion.views import (
    publish as publish_parse_task,
    review as review_parse_task,
    retry as retry_parse_task,
    task_list as parse_task_list,
    task_detail as parse_task_detail,
)

urlpatterns = [
    path('api/conversation/runs/<int:pk>/clarifications/<uuid:request_id>/answer/', run_clarification_answer_endpoint),
    path('api/installation/status/', installation_status),
    path('api/uploads/progress/', upload_progress),
    path('api/model-configurations/available/', available_chat),
    path('api/model-configurations/<int:pk>/open/', open_model),
    path('api/model-configurations/<int:pk>/disable/', disable_model),
    path('api/installation/initialize/', installation_initialize),
    path('api/identity/users/', user_collection),
    path('api/agent-skills/', business_skill_collection),
    path('api/agent-skills/<int:pk>/', business_skill_detail),
    path('api/agent-skills/<int:pk>/publish/', business_skill_publish),
    path('api/agent-skills/<int:pk>/availability/', business_skill_availability),
    path('api/conversation/projects/<int:pk>/instructions/', project_instructions),
    path('api/management/backups/', backup_configuration),
    path('api/management/readiness/', workspace_readiness),
    path('api/management/backups/probe/', backup_probe),
    path('api/management/backups/enabled/', backup_enabled),
    path('api/management/users/', management_users),
    path('api/management/logs/', management_logs),
    path('api/management/groups/', management_groups),
    path('api/management/groups/<int:group_id>/', management_group_detail),
    path('api/management/groups/<int:group_id>/memberships/', management_group_members),
    path('api/management/groups/<int:group_id>/files/', management_group_file_assignment),
    path('api/management/file-candidates/', management_file_candidates),
    path('api/management/file-assignments/', management_file_assignments),
    path('api/management/file-assignments/<int:pk>/', management_file_assignment_detail),
    path('api/identity/notifications/', notification_collection),
    path('api/identity/notifications/<int:pk>/', notification_detail),
    path('api/groups/', group_collection),
    path('api/groups/creation-capability/', creation_capability),
    path('api/groups/creation-candidates/', group_creation_candidates),
    path('api/groups/<int:group_id>/', group_detail),
    path('api/groups/<int:group_id>/memberships/', group_memberships),
    path('api/groups/<int:group_id>/memberships/<int:user_id>/removal/', member_removal),
    path('api/documents/qa-candidates/', qa_candidate_collection),
    path('api/documents/<int:pk>/private-deletion/', private_deletion),
    path('api/groups/<int:group_id>/files/', group_files),
    path('api/groups/<int:group_id>/share-candidates/', group_share_candidates),
    path('api/groups/<int:group_id>/files/<int:pk>/visibility/', group_file_visibility),
    path('api/groups/<int:group_id>/files/<int:pk>/administrative-control/', group_file_administrative_control),
    path('api/groups/<int:group_id>/files/<int:pk>/', group_file_detail),
    path('api/groups/<int:pk>/invitations/', invitation_collection),
    path('api/groups/<int:pk>/invitations/<int:invitation_id>/', invitation_detail),
    path('api/groups/<int:pk>/join-requests/', membership_request, {'kind': 'join'}),
    path('api/groups/<int:pk>/leave-requests/', membership_request, {'kind': 'leave'}),
    path('api/documents/versions/<int:pk>/standard-governance/', standard_governance_collection),
    path('api/documents/standard-governance/<int:pk>/<str:decision>/', standard_governance_decision),
    path('api/documents/versions/<int:pk>/standard-adoptions/', standard_adoption_collection),
    path('api/documents/standard-adoptions/<int:pk>/<str:decision>/', standard_adoption_decision),
    path('api/identity/break-glass/', include('identity.break_glass_urls')),
    path('api/agents/workflows/', workflow_collection),
    path('api/agents/workflows/<int:pk>/', workflow_detail),
    path('api/agents/model-plans/', model_plan_collection),
    path('api/agents/model-plans/<int:pk>/', model_plan_detail),
    path('api/model-configurations/', model_configurations),
    path('api/model-configurations/test/', test_model_connection),
    path('api/model-configurations/<int:pk>/activate/', activate_model),
    path('api/identity/users/<int:pk>/state/', views.change_state),
    path('api/identity/users/<int:pk>/group-creation/', change_group_creation_capability),
    path('api/identity/users/<int:pk>/', user_deletion),
    path('api/projects/', ProjectViewSet.as_view({'get': 'list'})),
    path('api/organizations/', OrganizationViewSet.as_view({'get': 'list'})),
    path('api/organizations/<int:pk>/memberships/', OrganizationViewSet.as_view({'get': 'members', 'post': 'members'})),
    path('api/organizations/<int:pk>/memberships/<int:subject_id>/', OrganizationViewSet.as_view({'delete': 'members'})),
    path('api/organizations/<int:pk>/projects/', OrganizationViewSet.as_view({'post': 'projects'})),
    path('api/projects/<int:pk>/', ProjectViewSet.as_view({'get': 'retrieve'})),
    path('api/projects/<int:pk>/intake-routing/', ProjectViewSet.as_view({'get': 'intake_routing', 'put': 'intake_routing'})),
    path('api/projects/<int:pk>/knowledge-bases/', ProjectViewSet.as_view({'get': 'libraries', 'post': 'libraries'})),
    path('api/projects/<int:pk>/knowledge-bases/<int:library_id>/', ProjectViewSet.as_view({'patch': 'libraries'})),
    path('api/projects/<int:pk>/access-requests/', ProjectViewSet.as_view({'post': 'request_access'})),
    path('api/projects/<int:pk>/memberships/', ProjectViewSet.as_view({'get': 'members', 'post': 'membership'})),
    path('api/projects/<int:pk>/memberships/<int:subject_id>/', ProjectViewSet.as_view({'delete': 'revoke'})),
    path('api/knowledge-bases/', KnowledgeBaseViewSet.as_view({'get': 'list'})),
    path('api/knowledge-bases/<int:pk>/', KnowledgeBaseViewSet.as_view({'get': 'retrieve'})),
    path('api/knowledge-bases/<int:pk>/grants/', KnowledgeBaseViewSet.as_view({'post': 'create'})),
    path('api/knowledge-bases/<int:pk>/memberships/', KnowledgeBaseViewSet.as_view({'get': 'members', 'post': 'members'})),
    path('api/knowledge-bases/<int:pk>/memberships/<int:subject_id>/', KnowledgeBaseViewSet.as_view({'delete': 'members'})),
    path('api/knowledge-bases/<int:pk>/action-grants/', KnowledgeBaseViewSet.as_view({'post': 'action_grant'})),
    path('api/knowledge-bases/<int:pk>/access-requests/', KnowledgeBaseViewSet.as_view({'post': 'request_access'})),
    path('api/knowledge-bases/<int:pk>/grants/<int:subject_id>/', KnowledgeBaseViewSet.as_view({'delete': 'revoke'})),
    path('api/access-requests/', AccessRequestViewSet.as_view({'get': 'list'})),
    path('api/access-requests/<int:pk>/approve/', AccessRequestViewSet.as_view({'post': 'approve'})),
    path('api/access-requests/<int:pk>/reject/', AccessRequestViewSet.as_view({'post': 'reject'})),
    path('api/access-requests/<int:pk>/cancel/', AccessRequestViewSet.as_view({'post': 'cancel'})),
    path('api/documents/uploads/', UploadViewSet.as_view({'post': 'create'})),
    path('api/documents/upload-policy/', upload_policy),
    path('api/documents/intake-reviews/', intake_review_list),
    path('api/documents/upload-sessions/', UploadViewSet.as_view({'post': 'initiate'})),
    path('api/documents/upload-sessions/<int:pk>/', UploadViewSet.as_view({'get': 'session_status', 'patch': 'append', 'post': 'finalize', 'delete': 'destroy'})),
    path('api/documents/upload-sessions/<int:pk>/assignment/', upload_assignment),
    path('api/documents/upload-sessions/<int:pk>/cancel-group-share/', cancel_upload_group_share),
    path('api/documents/uploads/<int:pk>/', UploadViewSet.as_view({'delete': 'destroy'})),
    path('api/documents/versions/<int:pk>/', UploadViewSet.as_view({'get': 'retrieve'})),
    path('api/documents/', document_list),
    path('api/documents/<int:pk>/moderation/', document_moderation),
    path('api/documents/<int:pk>/conversation-preference/', conversation_preference),
    path('api/documents/<int:pk>/personal-state/', personal_file_state),
    path('api/documents/versions/<int:pk>/content/', version_content),
    path('api/documents/versions/<int:pk>/parses/', version_parse_history),
    path('api/documents/versions/<int:pk>/structure/', version_structure),
    path('api/documents/versions/<int:pk>/governance/', version_governance),
    path('api/documents/versions/<int:pk>/deletion/', version_deletion),
    path('api/documents/versions/<int:pk>/deletion/reapprove/', version_deletion_reapproval),
    path('api/documents/versions/<int:pk>/preview/', version_preview),
    path('api/documents/versions/<int:pk>/download/', download_version),
    path('api/documents/exports/', export_versions),
    path('api/documents/versions/<int:pk>/withdraw/', UploadViewSet.as_view({'post': 'withdraw'})),
    path('api/search/', SearchViewSet.as_view({'get': 'list'})),
    path('api/search/index/', index_configuration),
    path('api/conversation/stream/', stream_answer),
    path('api/conversation/runs/', create_run_endpoint),
    path('api/conversation/history/', conversation_list_endpoint),
    path('api/conversation/projects/', project_collection),
    path('api/conversation/projects/<int:pk>/', project_detail),
    path('api/conversation/projects/<int:pk>/conversations/', project_conversations),
    path('api/conversation/history/<int:pk>/project/', conversation_project),
    path('api/conversation/history/<int:pk>/scope/', conversation_scope),
    path('api/conversation/history/<int:pk>/', conversation_history_endpoint),
    path('api/conversation/runs/<int:pk>/', run_status_endpoint),
    path('api/conversation/runs/<int:pk>/artifacts/', run_artifacts_endpoint),
    path('api/conversation/runs/<int:pk>/cancel/', run_cancel_endpoint),
    path('api/conversation/runs/<int:pk>/replay/', run_replay_endpoint),
    *([path('api/', include('knowledge_graph.urls'))] if settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED else []),
    path('api/management/resource-pressure/', resource_pressure_status),
    path('api/management/web-search/', web_search_policy),
    path('api/management/resource-pressure/release/', resource_pressure_release),
    path('api/health/', health),
    path('api/operations/runtime/', runtime_status),
    path('api/reviews/', ReviewViewSet.as_view({'get': 'list'})),
    path('api/reviews/<int:pk>/', ReviewViewSet.as_view({'put': 'update'})),
    path('api/feedback/', feedback_collection),
    path('api/feedback/<int:pk>/review/', feedback_review),
    path('api/ingestion/tasks/<int:pk>/retry/', retry_parse_task),
    path('api/ingestion/tasks/', parse_task_list),
    path('api/ingestion/tasks/<int:pk>/', parse_task_detail),
    path('api/ingestion/tasks/<int:pk>/publish/', publish_parse_task),
    path('api/ingestion/tasks/<int:pk>/review/', review_parse_task),
    path('api/identity/csrf/', views.csrf),
    path('api/identity/login/', views.sign_in),
    path('api/identity/password/', change_password),
    path('api/identity/mfa/', voluntary_mfa_views.state),
    path('api/identity/mfa/enroll/', voluntary_mfa_views.enroll),
    path('api/identity/mfa/confirm/', voluntary_mfa_views.confirm),
    path('api/identity/mfa/disable/', voluntary_mfa_views.disable),
    path('api/identity/mfa/recovery-codes/', voluntary_mfa_views.recovery_codes),
    path('api/identity/mfa/challenge/', voluntary_mfa_views.challenge),
    path('api/identity/me/', views.me),
    path('api/identity/logout/', views.sign_out),
]
