"""Формы ручного ввода остатков и проверка их версии перед изменением."""

from django import forms
from django.core import signing

from .forms import StockForm
from .models import Spares
from .stock_adjustments import stock_version

STOCK_REVISION_SALT = 'spares.stock.correction'


class SpareCatalogForm(forms.ModelForm):
    """Позволяет вручную выбрать и подтвердить категорию, сохраняя источник назначения."""

    confirm_category = forms.BooleanField(
        label='Категория проверена', required=False,
        help_text='Подтвердите выбранную категорию после проверки. Автоматические назначения требуют проверки.',
    )

    def __init__(self, *args, **kwargs):
        """Запомнить исходную категорию до обработки значений формы."""
        super().__init__(*args, **kwargs)
        self.category_before = self.instance.category_id
        self.fields['category'].empty_label = 'Не определено'
        if self.instance.pk:
            self.fields['category'].help_text = self.instance.category_status

    def save(self, commit=True):
        """Зафиксировать ручной выбор, не стирая метаданные при обычной правке названия."""
        instance = super().save(commit=False)
        if instance.category_id != self.category_before or self.cleaned_data.get('confirm_category'):
            instance.category_source = 'manual'
            instance.category_confidence = None
            instance.category_rule = ''
            instance.category_needs_review = (
                instance.category_id is None or instance.category.code == 'unknown'
                or not self.cleaned_data.get('confirm_category')
            )
        if commit:
            instance.save()
            self.save_m2m()
        return instance

    class Meta:
        """Ограничить редактирование полями справочника без служебной уверенности."""

        model = Spares
        fields = ('name', 'sku', 'category')


def validate_stock_version(token, expected):
    """Проверяет подпись и совпадение снимка остатка с текущим состоянием."""
    try:
        revision = signing.loads(token, salt=STOCK_REVISION_SALT)
    except signing.BadSignature:
        revision = None
    if revision != expected:
        raise forms.ValidationError(
            'Остаток изменился после открытия формы. Откройте актуальную запись и повторите операцию.',
        )
    return token


class ManualStockForm(StockForm):
    """Проверяет причину ручного изменения количества на складе."""
    reason = forms.CharField(
        label='Причина корректировки',
        max_length=500,
        required=False,
        widget=forms.Textarea(attrs={'rows': 3}),
        help_text='Укажите причину, если меняете фактический остаток. Например, «Пересчёт по ведомости № 12».',
    )

    def __init__(self, *args, **kwargs):
        """Запоминает фактический остаток до заполнения формы."""
        super().__init__(*args, **kwargs)
        self.balance_before = self.instance.actual_balance

    def clean(self):
        """Требует причину, когда введённое количество отличается от исходного."""
        data = super().clean()
        balance = data.get('actual_balance')
        if balance is not None and balance != self.balance_before and not data.get('reason'):
            self.add_error('reason', 'Укажите причину изменения остатка.')
        return data


class StockCorrectionForm(ManualStockForm):
    """Защищает корректировку существующего остатка от устаревшей формы."""
    revision = forms.CharField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, **kwargs):
        """Подписывает текущее состояние остатка для скрытого поля формы."""
        super().__init__(*args, **kwargs)
        self.stock_revision = stock_version(self.instance)
        self.initial['revision'] = signing.dumps(self.stock_revision, salt=STOCK_REVISION_SALT)

    def clean_revision(self):
        """Отклоняет форму, если остаток изменился с момента открытия."""
        return validate_stock_version(self.cleaned_data['revision'], self.stock_revision)
