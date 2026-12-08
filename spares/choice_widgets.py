"""Виджеты поиска в больших справочниках без включения всех вариантов в HTML."""

from django import forms
from django.forms.models import ModelChoiceIteratorValue
from django.urls import reverse_lazy


class RemoteChoiceSelect(forms.Select):
    """Отображает только выбранную запись, сохраняя серверную проверку ModelChoiceField."""

    class Media:
        """Подключает уже включённые в проект библиотеки для самостоятельных форм справочников."""
        css = {'all': ('libs/select2/css/select2.min.css',)}
        js = ('libs/jquery/jquery.min.js', 'libs/select2/js/select2.min.js',
              'libs/select2/js/i18n/ru.js', 'js/pages/warehouse-choice.js')

    def __init__(self, lookup='stock', attrs=None, choices=()):
        """Задаёт адрес поиска и подключает существующее оформление списков с поиском."""
        super().__init__({
            'class': 'form-select warehouse-choice',
            'data-lookup-url': reverse_lazy(f'lookups:{lookup}'),
            'data-placeholder': 'Введите название или артикул',
            **(attrs or {}),
        }, choices)

    def optgroups(self, name, value, attrs=None):
        """Запрашивает лишь выбранные идентификаторы вместо обхода всего справочника."""
        original = self.choices
        field = getattr(original, 'field', None)
        options = [('', (field.empty_label or 'Выберите запись') if field is not None else 'Выберите запись')]
        if field is not None:
            selected = [item for item in value if str(item).isascii() and str(item).isdecimal() and len(str(item)) <= 18]
            for item in field.queryset.filter(pk__in=selected) if selected else ():
                options.append((ModelChoiceIteratorValue(field.prepare_value(item), item), field.label_from_instance(item)))
        self.choices = options
        try:
            return super().optgroups(name, value, attrs)
        finally:
            self.choices = original


class RemoteMultipleChoiceSelect(RemoteChoiceSelect):
    """Ищет несколько выбранных записей без выгрузки полного справочника в страницу."""

    allow_multiple_selected = True
