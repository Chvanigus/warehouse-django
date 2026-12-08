"""Ручная проверка и подтверждение объединения дублей запчастей."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View

from .models import Warehouses
from .spare_merge_forms import SpareMergeConfirmationForm, SpareMergeSelectionForm
from .warehouse_access import is_director


class SpareMergeAccessMixin(LoginRequiredMixin, PermissionRequiredMixin):
    """Открывает объединение проверяющему с отдельным правом, исключая директора."""

    permission_required = ('spares.view_spares', 'spares.merge_spares')

    def has_permission(self):
        """Проверяет право объединения и запрет изменений для роли директора."""
        return super().has_permission() and not is_director(self.request.user)

    def preview_response(self, preview, *, form=None, status=200):
        """Показывает проверенный сервисом снимок и названия доступных затронутых складов."""
        confirmation_form = form or SpareMergeConfirmationForm(initial={'confirmation': preview.get('confirmation', '')})
        warehouses = Warehouses.objects.filter(pk__in=preview.get('warehouse_ids', [])).order_by('name', 'pk')
        query = urlencode({'target': preview['target']['id'], 'sources': [item['id'] for item in preview['sources']]}, doseq=True)
        return render(self.request, 'spares/merges/preview.html', {
            'preview': preview, 'form': confirmation_form, 'warehouses': warehouses,
            'selection_url': reverse('spares:spare_merge') + '?' + query,
        }, status=status)


class SpareMergeSelectView(SpareMergeAccessMixin, View):
    """Выбирает основную запчасть и показывает последствия перед подтверждением."""

    http_method_names = ['get', 'head', 'post', 'options']

    def get(self, request):
        """Подставляет ограниченный список кандидатов из выбранной группы качества данных."""
        sources = request.GET.getlist('sources')
        form = SpareMergeSelectionForm(initial={'target': request.GET.get('target'), 'sources': sources[:20]})
        return render(request, 'spares/merges/select.html', {'form': form, 'truncated': len(sources) > 20})

    def post(self, request):
        """Проверяет выбранные записи и готовит подписанный снимок без изменения справочника."""
        from .spare_merge_services import preview_spare_merge
        form = SpareMergeSelectionForm(request.POST)
        if form.is_valid():
            try:
                preview = preview_spare_merge(target_id=form.cleaned_data['target'].pk,
                                              source_ids=[item.pk for item in form.cleaned_data['sources']], actor=request.user)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                return self.preview_response(preview)
        return render(request, 'spares/merges/select.html', {'form': form})


class SpareMergeConfirmView(SpareMergeAccessMixin, View):
    """Применяет только явно подтверждённый и актуальный подписанный снимок."""

    http_method_names = ['post', 'options']

    def post(self, request):
        """Повторно проверяет снимок, причину и доступ перед транзакционным объединением."""
        from .spare_merge_services import merge_spares, preview_from_confirmation
        form = SpareMergeConfirmationForm(request.POST)
        try:
            preview = preview_from_confirmation(confirmation=request.POST.get('confirmation', ''), actor=request.user)
        except ValidationError as error:
            return render(request, 'spares/merges/restart.html', {'errors': error.messages}, status=400)
        if not form.is_valid():
            return self.preview_response(preview, form=form)
        try:
            audit = merge_spares(confirmation=form.cleaned_data['confirmation'], actor=request.user, reason=form.cleaned_data['reason'])
        except ValidationError as error:
            return render(request, 'spares/merges/restart.html', {'errors': error.messages}, status=400)
        messages.success(request, f'Дубли объединены. Основная запись: «{audit.target.name}» (ID {audit.target_id}). Запись журнала № {audit.pk}.')
        return redirect('spares:data_quality')
