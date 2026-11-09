"""Управление обычными складскими учётными записями через интерфейс приложения."""

from re import escape

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.db.models import Count, Min, Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import CreateView, FormView, ListView, UpdateView

from .permission_views import CurrentPermissionPostMixin
from .pagination import BoundedPaginationMixin
from .warehouse_access import has_global_warehouse_access
from .warehouse_admin_forms import (
    WarehouseUserCreateForm,
    WarehouseUserFilterForm,
    WarehouseUserPasswordForm,
    WarehouseUserUpdateForm,
    safe_warehouse_groups,
)
from .warehouse_roles import WAREHOUSE_ROLE_LABELS, WAREHOUSE_ROLES


def managed_warehouse_users(groups):
    """Возвращает обычных сотрудников, включая ещё не получивших складскую роль."""
    group_ids = [group.pk for group in groups.values()]
    return (
        get_user_model().objects.filter(is_staff=False, is_superuser=False, user_permissions__isnull=True)
        .annotate(group_count=Count('groups', distinct=True), warehouse_group=Min('groups__name'))
        .filter(Q(group_count=0) | Q(group_count=1, groups__in=group_ids))
        .order_by('username', 'pk')
    )


def account_role(account, groups):
    """Определяет единственную проверенную роль, не скрывая старые учётные записи."""
    memberships = list(account.groups.all())
    if len(memberships) == 1:
        return next((key for key, group in groups.items() if group.pk == memberships[0].pk), None)
    return None


def requires_role_conversion(account, groups):
    """Отмечает сторонние привилегии, которые снимаются только явным решением суперпользователя."""
    return account.is_staff or account.user_permissions.exists() or (
        account.groups.exists() and account_role(account, groups) is None
    )


class WarehouseUserManagementMixin(LoginRequiredMixin, PermissionRequiredMixin):
    """Ограничивает раздел администраторами складских учётных записей."""

    permission_required = 'spares.manage_warehouse_users'
    success_url = reverse_lazy('warehouse_admin:users')

    @cached_property
    def configured_groups(self):
        """Загружает проверенные группы один раз для текущего запроса."""
        return safe_warehouse_groups()

    def editable_accounts(self):
        """Даёт суперпользователю работу со старыми аккаунтами без изменения суперпользователей."""
        if self.request.user.is_superuser:
            return get_user_model().objects.filter(is_superuser=False).order_by('username', 'pk')
        return managed_warehouse_users(self.configured_groups)

    def editable_account(self, pk):
        """Блокирует строку перед проверкой системных флагов и сохранением разрешённых полей."""
        if self.request.method == 'POST':
            get_object_or_404(get_user_model().objects.select_for_update(), pk=pk)
        return get_object_or_404(self.editable_accounts(), pk=pk)


class WarehouseUserListView(BoundedPaginationMixin, WarehouseUserManagementMixin, ListView):
    """Показывает доступные для управления учётные записи сотрудников."""

    template_name = 'spares/warehouse_admin/users.html'

    @cached_property
    def filters(self):
        """Проверяет параметры поиска и фильтрации списка."""
        return WarehouseUserFilterForm(self.request.GET or None)

    def get_queryset(self):
        """Ограничивает список по логину или имени, роли и активности."""
        if self.request.user.is_superuser:
            accounts = get_user_model().objects.annotate(
                group_count=Count('groups', distinct=True), warehouse_group=Min('groups__name'),
            ).order_by('username', 'pk')
        else:
            accounts = managed_warehouse_users(self.configured_groups)
        accounts = accounts.prefetch_related(
            'groups', 'user_permissions', 'responsible_warehouse_groups__warehouses',
        )
        if not self.filters.is_bound:
            return accounts
        if not self.filters.is_valid():
            return accounts.none()
        values = self.filters.cleaned_data
        if values['q']:
            pattern = escape(values['q'])
            accounts = accounts.filter(Q(username__iregex=pattern) | Q(first_name__iregex=pattern))
        if values['role'] == 'unassigned':
            accounts = accounts.exclude(groups__name__in=WAREHOUSE_ROLES.values())
        elif values['role']:
            accounts = accounts.filter(groups__name=WAREHOUSE_ROLES[values['role']])
        if values['status']:
            accounts = accounts.filter(is_active=values['status'] == 'active')
        return accounts

    def get_context_data(self, **kwargs):
        """Передаёт в шаблон фильтры и русские названия ролей сотрудников."""
        context = super().get_context_data(**kwargs)
        rows = []
        for account in context['object_list']:
            role_key = account_role(account, self.configured_groups)
            if account.is_superuser:
                label = 'Суперпользователь · системная учётная запись'
            elif requires_role_conversion(account, self.configured_groups):
                label = 'Прежние права · требуется выбор роли'
            else:
                label = WAREHOUSE_ROLE_LABELS.get(role_key, 'Без роли')
            account.requires_conversion = requires_role_conversion(account, self.configured_groups)
            account.scope_groups = list(account.responsible_warehouse_groups.all())
            account.has_global_scope = has_global_warehouse_access(account)
            rows.append((account, label))
        context.update(
            filters=self.filters, rows=rows, can_add=bool(self.configured_groups),
            unavailable_roles=[label for role, label in WAREHOUSE_ROLE_LABELS.items() if role not in self.configured_groups],
        )
        return context


class WarehouseUserWriteMixin(CurrentPermissionPostMixin, WarehouseUserManagementMixin):
    """Сохраняет учётную запись и назначает ровно одну выбранную складскую роль."""

    template_name = 'spares/warehouse_admin/account_form.html'

    def form_valid(self, form):
        """Сохраняет поля учётной записи и заменяет членство в складской группе."""
        if form.cleaned_data.get('convert_legacy'):
            form.instance.is_staff = False
        response = super().form_valid(form)
        self.object.groups.set([form.cleaned_data['role']])
        self.object.responsible_warehouse_groups.set(form.cleaned_data['warehouse_groups'])
        if form.cleaned_data.get('convert_legacy'):
            self.object.user_permissions.clear()
        messages.success(self.request, self.success_message)
        return response


@method_decorator(sensitive_post_parameters('password1', 'password2'), name='dispatch')
@method_decorator(never_cache, name='dispatch')
class WarehouseUserCreateView(WarehouseUserWriteMixin, CreateView):
    """Регистрирует сотрудника с паролем и выбранной ролью."""

    form_class = WarehouseUserCreateForm
    extra_context = {'title': 'Добавить сотрудника'}
    success_message = 'Сотрудник добавлен.'


class WarehouseUserUpdateView(WarehouseUserWriteMixin, UpdateView):
    """Изменяет имя, роль и состояние доступной учётной записи."""

    form_class = WarehouseUserUpdateForm
    context_object_name = 'account'
    extra_context = {'title': 'Изменить сотрудника'}
    success_message = 'Изменения сохранены.'

    def get_queryset(self):
        """Исключает привилегированные и внешние учётные записи из редактирования."""
        return self.editable_accounts()

    def get_object(self, queryset=None):
        """После блокировки повторно проверяет, что целевая учётная запись доступна."""
        return self.editable_account(self.kwargs['pk'])

    def get_form_kwargs(self):
        """Передаёт администратора в форму для защиты его собственной учётной записи."""
        return {
            **super().get_form_kwargs(), 'actor': self.request.user,
            'role_key': account_role(self.object, self.configured_groups),
            'requires_conversion': requires_role_conversion(self.object, self.configured_groups),
        }


@method_decorator(sensitive_post_parameters('new_password1', 'new_password2'), name='dispatch')
@method_decorator(never_cache, name='dispatch')
class WarehouseUserPasswordView(CurrentPermissionPostMixin, WarehouseUserManagementMixin, FormView):
    """Назначает новый пароль другому сотруднику из управляемого списка."""

    template_name = 'spares/warehouse_admin/account_form.html'
    form_class = WarehouseUserPasswordForm
    extra_context = {'title': 'Задать новый пароль'}

    def get(self, request, *args, **kwargs):
        """Открывает форму с проверкой текущего пароля для собственной учётной записи."""
        if kwargs['pk'] == request.user.pk:
            return redirect('spares:password_change')
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Направляет собственную смену пароля в защищённую форму."""
        if kwargs['pk'] == request.user.pk:
            return redirect('spares:password_change')
        return super().post(request, *args, **kwargs)

    @cached_property
    def account(self):
        """Проверяет, что сотрудник доступен администратору для управления."""
        return self.editable_account(self.kwargs['pk'])

    def get_form_kwargs(self):
        """Передаёт выбранного сотрудника для проверки сложности нового пароля."""
        return {**super().get_form_kwargs(), 'user': self.account}

    def get_context_data(self, **kwargs):
        """Показывает логин сотрудника, для которого меняется пароль."""
        return super().get_context_data(account=self.account, **kwargs)

    def form_valid(self, form):
        """Сохраняет новый пароль сотрудника и подтверждает действие."""
        form.save()
        messages.success(self.request, 'Новый пароль сохранён.')
        return super().form_valid(form)
