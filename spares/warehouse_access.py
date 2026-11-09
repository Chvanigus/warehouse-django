"""Области доступа к складам для списков, выгрузок, форм и проведения операций."""
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.contrib.auth.context_processors import PermLookupDict, PermWrapper

SAFE_METHODS = {'GET', 'HEAD', 'OPTIONS'}


def is_director(user):
    """Определяет режим просмотра директора с приоритетом над старыми лишними правами."""
    from .warehouse_roles import WAREHOUSE_ROLES
    return bool(user and user.is_authenticated and user.is_active and not user.is_superuser
                and user.groups.filter(name=WAREHOUSE_ROLES['director']).exists())


def has_global_warehouse_access(user):
    """Проверяет доступ ко всем складам независимо от назначений ответственности."""
    return bool(user and user.is_authenticated and user.is_active
                and (user.is_superuser or user.has_perm('spares.manage_warehouse_users') or is_director(user)))


def accessible_warehouses(user):
    """Возвращает все разрешённые склады либо пустую область неназначенного пользователя."""
    from .models import Warehouses
    if not user or not user.is_authenticated or not user.is_active:
        return Warehouses.objects.none()
    if has_global_warehouse_access(user):
        return Warehouses.objects.all()
    return Warehouses.objects.filter(warehouse_groups__responsible_users=user).distinct()


def require_warehouse_access(user, *warehouses, write=False):
    """Проверяет все затронутые склады перед изменением и запрещает запись директору."""
    if not user or not user.is_authenticated or not user.is_active or (write and is_director(user)):
        raise PermissionDenied('Действие недоступно для этой роли.')
    ids = {getattr(value, 'pk', value) for value in warehouses if value is not None}
    if has_global_warehouse_access(user):
        return
    if not ids or accessible_warehouses(user).filter(pk__in=ids).count() != len(ids):
        raise PermissionDenied('Нет доступа к выбранному складу.')


def filter_warehouse_queryset(queryset, user, *, write=False):
    """Ограничивает запрос по складской связи соответствующей модели."""
    if has_global_warehouse_access(user):
        return queryset.none() if write and is_director(user) else queryset
    ids = accessible_warehouses(user).values('pk')
    fields = {field.name for field in queryset.model._meta.fields}
    if queryset.model._meta.label_lower == 'spares.stockrequest':
        return queryset.filter(warehouses__in=ids).distinct()
    if queryset.model._meta.label_lower == 'spares.warehouses':
        return queryset.filter(pk__in=ids)
    if 'warehouse' in fields:
        if queryset.model._meta.model_name == 'stockminimum' and not write:
            return queryset.filter(Q(warehouse_id__in=ids) | Q(warehouse_id__isnull=True))
        return queryset.filter(warehouse_id__in=ids)
    if {'from_warehouse', 'to_warehouse'} <= fields:
        rule = (Q(from_warehouse_id__in=ids) & Q(to_warehouse_id__in=ids)) if write else (
            Q(from_warehouse_id__in=ids) | Q(to_warehouse_id__in=ids))
        return queryset.filter(rule)
    if 'stock' in fields:
        return queryset.filter(stock__warehouse_id__in=ids)
    return queryset


def scope_form(form, user):
    """Ограничивает варианты выбора и серверную проверку связанных объектов формы."""
    for field in form.fields.values():
        if hasattr(field, 'queryset') and field.queryset is not None:
            field.queryset = filter_warehouse_queryset(field.queryset, user)
    model = getattr(getattr(form, '_meta', None), 'model', None)
    if model and model._meta.model_name == 'stockminimum' and not has_global_warehouse_access(user):
        form.fields['warehouse'].required = True
    return form


class WarehouseScopedViewMixin:
    """Применяет область пользователя к объектам и формам стандартных представлений."""
    def get_queryset(self):
        """Ограничивает базовую выборку складами текущего пользователя."""
        return filter_warehouse_queryset(super().get_queryset(), self.request.user)

    def get_form(self, form_class=None):
        """Ограничивает связанные варианты выбора до проверки и отображения формы."""
        return scope_form(super().get_form(form_class), self.request.user)


class DirectorPermLookup(PermLookupDict):
    """Скрывает изменяющие действия директора даже при старых лишних разрешениях."""

    def __getitem__(self, name):
        """Разрешает в интерфейсе только просмотр складских моделей."""
        return self.app_label == 'spares' and name.startswith('view_') and super().__getitem__(name)

    def __bool__(self):
        """Не показывает директору меню административных приложений."""
        return self.app_label == 'spares' and super().__bool__()


class DirectorPermWrapper(PermWrapper):
    """Предоставляет шаблонам только права просмотра директора."""

    def __getitem__(self, app_label):
        """Возвращает ограниченный набор действий выбранного приложения."""
        return DirectorPermLookup(self.user, app_label)


def role_context(request):
    """Передаёт понятную роль и безопасные признаки доступных действий в шаблоны."""
    from .warehouse_roles import WAREHOUSE_ROLES
    user, label = request.user, ''
    if user.is_authenticated:
        if user.is_superuser:
            label = 'Суперпользователь'
        elif is_director(user):
            label = 'Директор · только просмотр'
        elif user.has_perm('spares.manage_warehouse_users'):
            label = 'Администратор'
        elif user.has_perm('spares.approve_stockrequest'):
            label = 'Проверяющий'
        elif user.groups.filter(name=WAREHOUSE_ROLES['operator']).exists():
            label = 'Оператор'
        else:
            label = 'Роль не назначена'
    context = {'warehouse_role_label': label, 'warehouse_is_director': is_director(user)}
    if context['warehouse_is_director']:
        context['perms'] = DirectorPermWrapper(user)
    return context


class WarehouseRoleMiddleware:
    """Не допускает изменяющие и административные запросы директора."""
    def __init__(self, get_response):
        """Сохраняет следующий обработчик цепочки запросов."""
        self.get_response = get_response

    def __call__(self, request):
        """Проверяет ограничения роли перед обращением к представлению."""
        if request.user.is_authenticated:
            director = is_director(request.user)
            if request.path.startswith('/admin/') and (director or not has_global_warehouse_access(request.user)):
                raise PermissionDenied('Используйте складской интерфейс для своей роли.')
            if director and request.path.startswith('/management/'):
                raise PermissionDenied('Директору недоступно администрирование пользователей.')
            if director and request.method not in SAFE_METHODS and request.path not in {'/login/', '/logout/', '/account/password/'}:
                raise PermissionDenied('Директору доступен только просмотр.')
        return self.get_response(request)

    def process_view(self, request, callback, callback_args, callback_kwargs):
        """Не открывает директору формы проведения и отмены по сохранённым прямым адресам."""
        if not is_director(request.user):
            return None
        view = getattr(callback, 'view_class', None)
        if view is None or request.path in {'/login/', '/logout/', '/account/password/'}:
            return None
        permissions = getattr(view, 'permission_required', ()) or ()
        if isinstance(permissions, str):
            permissions = (permissions,)
        action = getattr(view, 'permission_action', None) or getattr(view, 'action', None)
        if action in {'add', 'change', 'delete'} or any(
            name.split('.')[-1].startswith(('add_', 'change_', 'delete_', 'approve_', 'manage_'))
            for name in permissions
        ):
            raise PermissionDenied('Директору доступен только просмотр.')
        return None
