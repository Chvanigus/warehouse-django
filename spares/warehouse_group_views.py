"""Управление группами складов через прикладную административную панель."""

from django.contrib import messages
from django.urls import reverse_lazy
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from .models import WarehouseGroup
from .pagination import BoundedPaginationMixin
from .permission_views import CurrentPermissionPostMixin
from .warehouse_admin_views import WarehouseUserManagementMixin
from .warehouse_group_forms import WarehouseGroupForm


class WarehouseGroupManagementMixin(WarehouseUserManagementMixin):
    """Разрешает изменение областей доступа только администраторам складских пользователей."""

    model = WarehouseGroup
    success_url = reverse_lazy('warehouse_admin:groups')

    def get_queryset(self):
        """Сортирует группы и загружает состав без отдельного запроса на каждую строку."""
        return WarehouseGroup.objects.prefetch_related('warehouses', 'responsible_users').order_by('name', 'pk')


class WarehouseGroupListView(BoundedPaginationMixin, WarehouseGroupManagementMixin, ListView):
    """Показывает состав групп и назначенных ответственных."""

    template_name = 'spares/warehouse_admin/groups.html'


class WarehouseGroupWriteMixin(CurrentPermissionPostMixin, WarehouseGroupManagementMixin):
    """Повторно проверяет полномочия перед сохранением состава группы."""

    form_class = WarehouseGroupForm
    template_name = 'spares/warehouse_admin/group_form.html'

    def form_valid(self, form):
        """Подтверждает успешное сохранение состава группы."""
        response = super().form_valid(form)
        messages.success(self.request, 'Группа складов сохранена.')
        return response


class WarehouseGroupCreateView(WarehouseGroupWriteMixin, CreateView):
    """Создаёт новую группу складского доступа."""

    extra_context = {'title': 'Добавить группу складов'}


class WarehouseGroupUpdateView(WarehouseGroupWriteMixin, UpdateView):
    """Меняет описание группы, склады и ответственных."""

    extra_context = {'title': 'Изменить группу складов'}


class WarehouseGroupDeleteView(CurrentPermissionPostMixin, WarehouseGroupManagementMixin, DeleteView):
    """Удаляет только связь доступа; складские документы и учётные записи сохраняются."""

    template_name = 'spares/warehouse_admin/group_delete.html'

    def form_valid(self, form):
        """Удаляет группу и подтверждает результат без изменения связанных записей."""
        response = super().form_valid(form)
        messages.success(self.request, 'Группа складов удалена.')
        return response
