"""All optional graph URLs live with the graph implementation."""
from django.urls import path

from .candidate_views import candidate_collection, candidate_review
from .sync_views import graph_sync_run, graph_sync_status
from .views import EntityViewSet, personal_graph_view

urlpatterns = [
    path('entities/', EntityViewSet.as_view({'get': 'list'})),
    path('knowledge-graph/', personal_graph_view),
    path('management/graph-sync/', graph_sync_status),
    path('management/graph-sync/run/', graph_sync_run),
    path('graph-candidates/', candidate_collection),
    path('graph-candidates/<int:pk>/review/', candidate_review),
    path('entities/<int:pk>/', EntityViewSet.as_view({'get': 'retrieve'})),
    path('entities/merge/', EntityViewSet.as_view({'post': 'merge'})),
    path('entities/merge-options/', EntityViewSet.as_view({'get': 'merge_options'})),
    path('entities/merges/<int:pk>/revoke/', EntityViewSet.as_view({'post': 'revoke_merge'})),
    path('entities/aliases/<int:pk>/review/', EntityViewSet.as_view({'post': 'review_alias'})),
    path('entities/relations/<int:pk>/review/', EntityViewSet.as_view({'post': 'review_relation'})),
]
