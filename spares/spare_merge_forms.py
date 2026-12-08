"""Выбор основной запчасти, дублей и явное подтверждение объединения."""

from django import forms

from .choice_widgets import RemoteChoiceSelect, RemoteMultipleChoiceSelect
from .models import Spares


class MergeSpareChoiceField(forms.ModelChoiceField):
    """Различает одноимённые записи по постоянному идентификатору."""

    def label_from_instance(self, obj):
        """Добавляет ID к названию и артикулу в выбранном варианте."""
        return f'{obj} · ID {obj.pk}'


class MergeSpareMultipleChoiceField(forms.ModelMultipleChoiceField):
    """Различает несколько одноимённых дублей по их идентификаторам."""

    def label_from_instance(self, obj):
        """Показывает ID и исходное название каждого выбранного дубля."""
        return f'{obj} · ID {obj.pk}'


class SpareMergeSelectionForm(forms.Form):
    """Выбирает основную запись и от одного до двадцати дублей для предварительной сверки."""

    target = MergeSpareChoiceField(
        label='Основная запчасть', queryset=Spares.objects.none(),
        widget=RemoteChoiceSelect('spares', attrs={'data-show-id': '1'}),
        help_text='Её ID, название, артикул и категория сохранятся. Найдите по названию или артикулу.',
    )
    sources = MergeSpareMultipleChoiceField(
        label='Записи-дубли', queryset=Spares.objects.none(),
        widget=RemoteMultipleChoiceSelect('spares', attrs={'data-show-id': '1'}),
        help_text='Выберите до 20 записей. Каждая останется в архиве со ссылкой на основную запчасть.',
    )

    def __init__(self, *args, **kwargs):
        """Разрешает выбирать только действующие записи справочника."""
        super().__init__(*args, **kwargs)
        queryset = Spares.objects.active().select_related('category').order_by('name', 'pk')
        self.fields['target'].queryset = queryset
        self.fields['sources'].queryset = queryset

    def clean_sources(self):
        """Ограничивает размер одного проверяемого объединения."""
        sources = self.cleaned_data['sources']
        if len(sources) > 20:
            raise forms.ValidationError('За один раз можно объединить не более 20 дублей.')
        return sources

    def clean(self):
        """Не позволяет включить основную запись в список её дублей."""
        data = super().clean()
        if data.get('target') and data.get('sources') and data['target'] in data['sources']:
            self.add_error('sources', 'Основная запчасть уже выбрана выше. Уберите её из списка дублей.')
        return data


class SpareMergeConfirmationForm(forms.Form):
    """Требует причину и отдельное подтверждение проверенного снимка данных."""

    confirmation = forms.CharField(max_length=8192, widget=forms.HiddenInput)
    reason = forms.CharField(
        label='Причина объединения', max_length=500,
        help_text='Опишите, как вы проверили, что это одна запчасть. Причина сохранится в журнале.',
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
    )
    confirmed = forms.BooleanField(
        label='Я сверил основную запись, дубли, артикулы, категории и затронутые склады.',
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )
