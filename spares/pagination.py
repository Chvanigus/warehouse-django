"""Общая ограниченная пагинация складских списков и истории движения."""


PAGE_SIZES = (25, 50, 100)


def page_size(request, default=25):
    """Принимает только предусмотренные размеры, не позволяя выгрузить весь список в HTML."""
    value = request.GET.get('page_size', '')
    return int(value) if value in {str(size) for size in PAGE_SIZES} else default


def page_number(request, paginator):
    """Восстанавливает страницу для ошибочной, устаревшей или сохранённой ссылки."""
    value = request.GET.get('page', '1')
    if value == 'last':
        return paginator.num_pages
    if not value.isascii() or not value.isdecimal() or len(value) > 12:
        return 1
    return max(1, int(value))


def pagination_context(page):
    """Формирует короткий ряд страниц и данные для выбора размера списка."""
    return {
        'page_numbers': list(page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
        'page_ellipsis': page.paginator.ELLIPSIS,
        'page_sizes': PAGE_SIZES,
        'selected_page_size': page.paginator.per_page,
    }


class BoundedPaginationMixin:
    """Ограничивает SQL-выборку и задаёт единое поведение навигации всех журналов."""

    paginate_by = 25

    def get_paginate_by(self, queryset):
        """Выбирает безопасный размер страницы из параметров GET."""
        return page_size(self.request, self.paginate_by)

    def paginate_queryset(self, queryset, page_size):
        """Ограничивает запрос до вычисления строк и приводит страницу к доступному диапазону."""
        paginator = self.get_paginator(queryset, page_size, allow_empty_first_page=True)
        page = paginator.get_page(page_number(self.request, paginator))
        return paginator, page, page.object_list, page.has_other_pages()

    def get_context_data(self, **kwargs):
        """Добавляет компактный ряд номеров страниц к стандартному контексту списка."""
        context = super().get_context_data(**kwargs)
        if context.get('page_obj') is not None:
            context.update(pagination_context(context['page_obj']))
        return context
