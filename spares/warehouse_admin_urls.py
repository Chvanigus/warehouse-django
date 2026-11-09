"""Маршруты управления сотрудниками склада."""

from django.urls import path

from .warehouse_admin_views import (
    WarehouseUserCreateView,
    WarehouseUserListView,
    WarehouseUserPasswordView,
    WarehouseUserUpdateView,
)
from .warehouse_group_views import (
    WarehouseGroupCreateView, WarehouseGroupDeleteView, WarehouseGroupListView, WarehouseGroupUpdateView,
)


app_name = 'warehouse_admin'

urlpatterns = [
    path('', WarehouseUserListView.as_view(), name='users'),
    path('users/add/', WarehouseUserCreateView.as_view(), name='add'),
    path('users/<int:pk>/edit/', WarehouseUserUpdateView.as_view(), name='edit'),
    path('users/<int:pk>/password/', WarehouseUserPasswordView.as_view(), name='password'),
    path('groups/', WarehouseGroupListView.as_view(), name='groups'),
    path('groups/add/', WarehouseGroupCreateView.as_view(), name='group_add'),
    path('groups/<int:pk>/edit/', WarehouseGroupUpdateView.as_view(), name='group_edit'),
    path('groups/<int:pk>/delete/', WarehouseGroupDeleteView.as_view(), name='group_delete'),
]
