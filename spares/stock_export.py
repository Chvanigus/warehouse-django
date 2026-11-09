"""Полная выгрузка отобранных остатков с теми же правами и фильтрами, что у списка."""

from tempfile import TemporaryFile

from django.http import FileResponse, HttpResponseBadRequest
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .views import StockReportView
from .xlsx_cells import text_cell


HEADERS = ('Запчасть', 'Артикул', 'Категория', 'Категория на проверке', 'Склад', 'Фирма', 'Ед. изм.',
           'Остаток', 'Цена', 'Приход', 'Расход', 'По инвентаризации', 'Учёт на момент пересчёта', 'Расхождение', 'План')
WIDTHS = (38, 22, 28, 23, 28, 28, 14, 16, 16, 16, 16, 21, 28, 19, 32)


class StockExportView(StockReportView):
    """Отдаёт полный отбор XLSX без HTML-пагинации и с ограниченной памятью обработки."""

    http_method_names = ['get', 'head', 'options']

    def get(self, request, *args, **kwargs):
        """Проверяет фильтры, последовательно записывает строки и передаёт временный файл ответу."""
        if self.form.is_bound and not self.form.is_valid():
            return HttpResponseBadRequest('Исправьте фильтры остатков перед выгрузкой.')
        queryset = self.get_queryset()
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet('Остатки')
        sheet.freeze_panes = 'A2'
        for index, width in enumerate(WIDTHS, 1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        header = [WriteOnlyCell(sheet, value=value) for value in HEADERS]
        for cell in header:
            cell.font = Font(bold=True)
        sheet.append(header)
        for stock in queryset.iterator(chunk_size=500):
            text = (stock.spare.name, stock.spare.sku or '', stock.spare.category_name,
                    'Да' if stock.spare.category_needs_review else 'Нет', stock.warehouse.name,
                    stock.company.name, stock.measure.name if stock.measure else '')
            sheet.append([text_cell(sheet, value) for value in text] + [
                stock.actual_balance, stock.price, stock.input_quantity, stock.output_quantity,
                stock.inventory, stock.inventory_book_balance,
                text_cell(sheet, ('Да' if stock.discrepancy else 'Нет') if stock.inventory is not None else ''),
                text_cell(sheet, stock.plan),
            ])
        stream = TemporaryFile(suffix='.xlsx')
        try:
            workbook.save(stream)
            stream.seek(0)
        except BaseException:
            stream.close()
            raise
        finally:
            workbook.close()
        return FileResponse(stream, as_attachment=True, filename='warehouse-stock.xlsx',
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
