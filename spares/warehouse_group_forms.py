"""Назначение ответственных сотрудников и складов в группу доступа."""

from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q

from .models import WarehouseGroup


class WarehouseGroupForm(forms.ModelForm):
    """Меняет область доступа без выдачи системных ролей и привилегий."""

    class Meta:
        """Ограничивает редактирование описанием и составом области доступа."""

        model = WarehouseGroup
        fields = ('name', 'description', 'warehouses', 'responsible_users')
        labels = {
            'name': 'Название группы', 'description': 'Описание', 'warehouses': 'Склады',
            'responsible_users': 'Ответственные сотрудники',
        }
        help_texts = {
            'warehouses': 'Сотрудники группы получат доступ ко всем выбранным складам.',
            'responsible_users': 'Выберите активных сотрудников. Их складская роль задаёт доступные действия.',
        }
        widgets = {
            'description': forms.Textarea(attrs={'rows': 3}),
            'warehouses': forms.CheckboxSelectMultiple,
            'responsible_users': forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, **kwargs):
        """Предлагает активных сотрудников и сохраняет видимость ранее назначенных отключённых."""
        super().__init__(*args, **kwargs)
        assigned_ids = self.instance.responsible_users.values_list('pk', flat=True) if self.instance.pk else []
        self.fields['responsible_users'].queryset = get_user_model().objects.filter(
            Q(is_active=True) | Q(pk__in=assigned_ids),
        ).order_by('username', 'pk')
        self.fields['responsible_users'].label_from_instance = lambda account: (
            f'{account.get_username()}'
            f'{" · " + account.get_full_name() if account.get_full_name() else ""}'
            f'{" (отключён)" if not account.is_active else ""}'
        )
        self.fields['warehouses'].queryset = self.fields['warehouses'].queryset.order_by('name', 'pk')
