from django.urls import path

from . import break_glass_views as views


urlpatterns = [
    path('accounts/', views.accounts),
    path('accounts/<int:pk>/requests/', views.requests),
    path('accounts/<int:pk>/review/', views.review),
    path('requests/<int:pk>/approve/', views.approve),
    path('requests/<int:pk>/control/', views.control),
]
