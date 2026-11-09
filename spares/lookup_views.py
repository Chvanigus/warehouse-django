"""Постраничный поиск для полей выбора без загрузки справочников целиком."""

from re import escape

from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.db.models import Q
from django.http import JsonResponse
from django.views import View

from .models import Spares, Stock
from .warehouse_access import filter_warehouse_queryset


class LookupView(LoginRequiredMixin, PermissionRequiredMixin, View):
    """Проверяет доступ и возвращает одну небольшую страницу совпадений."""

    page_size = 25
    http_method_names = ['get', 'head', 'options']

    def result(self, item):
        """Формирует совместимый с полем поиска идентификатор и подпись."""
        return {'id': item.pk, 'text': str(item)}

    def get(self, request, *args, **kwargs):
        """Ограничивает запрос и определяет наличие следующей страницы без полного COUNT."""
        value = request.GET.get('page', '1')
        page = max(1, min(int(value), 10000)) if value.isascii() and value.isdecimal() and len(value) <= 6 else 1
        start = (page - 1) * self.page_size
        items = list(self.get_queryset()[start:start + self.page_size + 1])
        return JsonResponse({'results': [self.result(item) for item in items[:self.page_size]],
                             'more': len(items) > self.page_size})


class StockLookupView(LookupView):
    """Ищет положительный остаток только на доступных пользователю складах."""

    permission_required = 'spares.view_stock'
    positive_only = True

    def get_queryset(self):
        """Применяет буквальный поиск к запчасти, артикулу, складу и фирме до SQL-среза."""
        queryset = filter_warehouse_queryset(Stock.objects.all(), self.request.user)
        if self.positive_only:
            queryset = queryset.filter(actual_balance__gt=0)
        warehouse = self.request.GET.get('warehouse', '')
        if warehouse:
            if not warehouse.isascii() or not warehouse.isdecimal() or len(warehouse) > 18:
                return queryset.none()
            queryset = queryset.filter(warehouse_id=warehouse)
        pattern = escape(self.request.GET.get('q', '').strip()[:100])
        if pattern:
            queryset = queryset.filter(Q(spare__name__iregex=pattern) | Q(spare__sku__iregex=pattern)
                                       | Q(warehouse__name__iregex=pattern) | Q(company__name__iregex=pattern))
        return queryset.select_related('spare', 'warehouse', 'company', 'measure').order_by(
            'spare__name', 'warehouse__name', 'company__name', 'price', 'pk',
        )

    def result(self, item):
        """Передаёт количество, цену и единицу для предпросмотра списания."""
        return {**super().result(item), 'balance': format(item.actual_balance, 'f'),
                'available': format(item.actual_balance, 'f'), 'price': format(item.price, 'f'),
                'measure': str(item.measure) if item.measure else ''}


class InventoryStockLookupView(StockLookupView):
    """Ищет также нулевые и отрицательные позиции для фактической инвентаризации."""

    permission_required = 'spares.add_inventorysheet'
    positive_only = False


class SpareLookupView(LookupView):
    """Ищет название или артикул в общем справочнике номенклатуры."""

    permission_required = 'spares.view_spares'

    def get_queryset(self):
        """Возвращает стабильный порядок буквальных совпадений без загрузки всех запчастей."""
        queryset = Spares.objects.all()
        pattern = escape(self.request.GET.get('q', '').strip()[:100])
        if pattern:
            queryset = queryset.filter(Q(name__iregex=pattern) | Q(sku__iregex=pattern))
        return queryset.order_by('name', 'pk')
