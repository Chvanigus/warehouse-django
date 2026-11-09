"""Формы управления учётными записями сотрудников склада."""

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.contrib.auth.models import Group

from .models import WarehouseGroup
from .warehouse_roles import WAREHOUSE_ROLE_LABELS, WAREHOUSE_ROLE_PERMISSIONS, WAREHOUSE_ROLES


ROLE_CHOICES = tuple((key, WAREHOUSE_ROLE_LABELS[key]) for key in WAREHOUSE_ROLES)
ROLE_BY_GROUP = {name: key for key, name in WAREHOUSE_ROLES.items()}


def safe_warehouse_groups():
    """Возвращает только группы с полным штатным набором складских прав."""
    groups = Group.objects.filter(name__in=ROLE_BY_GROUP).prefetch_related('permissions__content_type')
    result = {}
    for group in groups:
        role = ROLE_BY_GROUP[group.name]
        actual_permissions = {
            (permission.content_type.app_label, permission.codename)
            for permission in group.permissions.all()
        }
        expected_permissions = {('spares', codename) for codename in WAREHOUSE_ROLE_PERMISSIONS[role]}
        if actual_permissions == expected_permissions:
            result[role] = group
    return result


class WarehouseRoleField(forms.ChoiceField):
    """Принимает только настроенную складскую роль и возвращает её группу."""

    def __init__(self):
        """Подготавливает список штатных ролей."""
        super().__init__(label='Роль', choices=(('', 'Выберите роль'), *ROLE_CHOICES))

    def clean(self, value):
        """Проверяет ключ роли и безопасную конфигурацию группы в базе."""
        role = super().clean(value)
        group = safe_warehouse_groups().get(role)
        if group is None:
            raise forms.ValidationError('Роль недоступна. Проверьте её настройку у администратора системы.')
        return group


class WarehouseUserFilterForm(forms.Form):
    """Фильтрует сотрудников по имени, складской роли и состоянию доступа."""

    q = forms.CharField(
        label='Поиск', required=False, max_length=150,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Логин или имя'}),
    )
    role = forms.ChoiceField(
        label='Роль', required=False, choices=(('', 'Все роли'), ('unassigned', 'Без роли'), *ROLE_CHOICES),
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    status = forms.ChoiceField(
        label='Статус', required=False, choices=(
            ('', 'Все статусы'), ('active', 'Активные'), ('inactive', 'Отключённые'),
        ),
        widget=forms.Select(attrs={'class': 'form-select'}),
    )


class WarehouseUserCreateForm(UserCreationForm):
    """Создаёт обычного сотрудника и проверяет пароль средствами Django."""

    role = WarehouseRoleField()
    warehouse_groups = forms.ModelMultipleChoiceField(
        label='Группы складов', queryset=WarehouseGroup.objects.none(), required=False,
        help_text='Выбранные группы задают доступные склады. Администратор и директор видят все склады.',
        widget=forms.SelectMultiple(attrs={'size': 5}),
    )
    field_order = ('username', 'first_name', 'role', 'warehouse_groups', 'is_active', 'password1', 'password2')

    def __init__(self, *args, **kwargs):
        """Предлагает доступные группы одновременно с выбором складской роли."""
        super().__init__(*args, **kwargs)
        self.fields['warehouse_groups'].queryset = WarehouseGroup.objects.order_by('name', 'pk')

    class Meta(UserCreationForm.Meta):
        """Ограничивает поля создания логином, именем и активностью."""

        model = get_user_model()
        fields = ('username', 'first_name', 'is_active')
        labels = {'username': 'Логин', 'first_name': 'Отображаемое имя', 'is_active': 'Учётная запись активна'}


class WarehouseUserUpdateForm(forms.ModelForm):
    """Меняет отображаемое имя, роль и доступ управляемого сотрудника."""

    role = WarehouseRoleField()
    warehouse_groups = forms.ModelMultipleChoiceField(
        label='Группы складов', queryset=WarehouseGroup.objects.none(), required=False,
        help_text='Выбранные группы задают доступные склады. Администратор и директор видят все склады.',
        widget=forms.SelectMultiple(attrs={'size': 5}),
    )
    field_order = ('first_name', 'role', 'warehouse_groups', 'is_active')

    class Meta:
        """Исключает логин, привилегии и прочие поля системной учётной записи."""

        model = get_user_model()
        fields = ('first_name', 'is_active')
        labels = {'first_name': 'Отображаемое имя', 'is_active': 'Учётная запись активна'}

    def __init__(self, *args, actor, role_key, requires_conversion=False, **kwargs):
        """Подставляет текущую роль и защищает доступ самого администратора."""
        super().__init__(*args, **kwargs)
        self.initial['role'] = '' if requires_conversion else role_key
        self.fields['warehouse_groups'].queryset = WarehouseGroup.objects.order_by('name', 'pk')
        self.initial['warehouse_groups'] = self.instance.responsible_warehouse_groups.all()
        if requires_conversion:
            self.fields['convert_legacy'] = forms.BooleanField(
                label='Перевести учётную запись на выбранную складскую роль',
                help_text='Прежние группы, прямые права и доступ к Django Admin будут сняты. Пароль сохранится.',
                required=True,
            )
        if self.instance.pk == actor.pk:
            self.fields['role'].disabled = True
            self.fields['is_active'].disabled = True

    def save(self, commit=True):
        """Сохраняет только разрешённые поля, не перезаписывая пароль и системные привилегии."""
        account = super().save(commit=False)
        if commit:
            fields = ['first_name', 'is_active']
            if self.cleaned_data.get('convert_legacy'):
                fields.append('is_staff')
            account.save(update_fields=fields)
            self.save_m2m()
        return account


class WarehouseUserPasswordForm(SetPasswordForm):
    """Задаёт новый пароль с проверкой совпадения и требований Django."""

    def save(self, commit=True):
        """Меняет только хеш пароля явно выбранной учётной записи."""
        account = super().save(commit=False)
        if commit:
            account.save(update_fields=['password'])
        return account
