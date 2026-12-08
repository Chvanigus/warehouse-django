"""Просмотр кандидатов в дубли и качества категорий без изменения складских данных."""

from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.utils.functional import cached_property
from django.urls import reverse
from django.views.generic import ListView

from .classification import find_name_duplicates
from .management.commands.analyze_spare_duplicates import stock_duplicate_groups
from .models import Spares, Stock
from .pagination import BoundedPaginationMixin
from .spare_suggestions import similar_name_groups
from .warehouse_access import filter_warehouse_queryset, is_director


class DataQualityView(BoundedPaginationMixin, LoginRequiredMixin, PermissionRequiredMixin, ListView):
    """Показывает по 25 групп кандидатов и до десяти записей внутри каждой группы."""

    template_name = 'spares/data_quality.html'
    http_method_names = ['get', 'head', 'options']
    context_object_name = 'duplicate_groups'

    def has_permission(self):
        """Разрешает страницу при просмотре номенклатуры или доступных складских остатков."""
        return self.request.user.has_perm('spares.view_spares') or self.request.user.has_perm('spares.view_stock')

    @cached_property
    def spare_records(self):
        """Загружает действующие названия один раз для точных групп и ручных подсказок."""
        return list(Spares.objects.active().order_by('pk').values('id', 'name', 'sku'))

    @cached_property
    def name_groups(self):
        """Использует тот же анализ точных и нормализованных имён, что команда отчёта."""
        if not self.request.user.has_perm('spares.view_spares'):
            return {}
        return find_name_duplicates(self.spare_records)

    @cached_property
    def similar_groups(self):
        """Показывает консервативные подсказки только по отдельному запросу пользователя."""
        return similar_name_groups(self.spare_records)

    @cached_property
    def stock_groups(self):
        """Сравнивает полный ключ только остатков на складах в области пользователя."""
        if not self.request.user.has_perm('spares.view_stock'):
            return []
        records = filter_warehouse_queryset(Stock.objects.all(), self.request.user).order_by('pk').values(
            'id', *Stock.key_fields,
        )
        return stock_duplicate_groups(records.iterator(chunk_size=500))

    def get_paginate_by(self, queryset):
        """Ограничивает страницу 25 группами независимо от произвольных параметров URL."""
        return 25

    def get_queryset(self):
        """Выбирает доступный вид анализа, не раскрывая чужие складские данные."""
        default = 'exact_name' if self.request.user.has_perm('spares.view_spares') else 'stock'
        self.kind = self.request.GET.get('kind', default)
        if self.kind == 'stock':
            if not self.request.user.has_perm('spares.view_stock'):
                raise PermissionDenied
            return self.stock_groups
        if self.kind in ('exact_name', 'normalized_name') and self.request.user.has_perm('spares.view_spares'):
            return self.name_groups[self.kind]
        if self.kind == 'similar_name' and self.request.user.has_perm('spares.view_spares'):
            return self.similar_groups
        raise PermissionDenied

    def get_context_data(self, **kwargs):
        """Добавляет счётчики и небольшие превью групп, сохраняя остальную выдачу за пагинацией."""
        context = super().get_context_data(**kwargs)
        can_spares = self.request.user.has_perm('spares.view_spares')
        can_stock = self.request.user.has_perm('spares.view_stock')
        can_merge = can_spares and self.request.user.has_perm('spares.merge_spares') and not is_director(self.request.user)
        context.update(kind=self.kind, can_view_spares=can_spares, can_view_stock=can_stock,
                       can_merge_spares=can_merge,
                       exact_count=len(self.name_groups.get('exact_name', [])),
                       normalized_count=len(self.name_groups.get('normalized_name', [])),
                       stock_duplicate_count=len(self.stock_groups), page_sizes=(25,))
        if can_spares:
            context['category_counts'] = Spares.objects.active().aggregate(
                unknown=Count('pk', filter=Q(category__isnull=True) | Q(category__code='unknown')),
                review=Count('pk', filter=Q(category_needs_review=True)),
            )
        if can_stock:
            context['negative_balance_count'] = filter_warehouse_queryset(
                Stock.objects.filter(actual_balance__lt=0), self.request.user,
            ).count()
        groups = [{**group, 'count': len(group['items']), 'preview': group['items'][:10]}
                  for group in context['duplicate_groups']]
        if self.kind == 'stock':
            ids = [item['id'] for group in groups for item in group['preview']]
            stocks = filter_warehouse_queryset(Stock.objects.filter(pk__in=ids), self.request.user).select_related(
                'spare', 'warehouse', 'company', 'measure',
            ).in_bulk()
            for group in groups:
                group['preview'] = [stocks[item['id']] for item in group['preview'] if item['id'] in stocks]
        elif can_merge:
            for group in groups:
                ids = [item['id'] for item in group['items']]
                group['merge_url'] = reverse('spares:spare_merge', query={'target': ids[0], 'sources': ids[1:22]})
        context['duplicate_groups'] = groups
        return context
