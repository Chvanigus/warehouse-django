"""Проверки полной выгрузки остатков и сохранения складской области доступа."""

from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from spares.models import Company, Spares, Stock, Warehouses
from spares.tests.scopes import assign_warehouses


class StockExportTests(TestCase):
    """Проверяет все страницы отбора, типы значений и ограничения доступа в XLSX."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт несколько страниц разрешённых остатков и отдельный закрытый склад."""
        cls.user = get_user_model().objects.create_user('stock-export-reader')
        cls.user.user_permissions.add(Permission.objects.get(content_type__app_label='spares', codename='view_stock'))
        cls.warehouse = Warehouses.objects.create(name='Отбор экспорта')
        cls.other = Warehouses.objects.create(name='Закрытый склад экспорта')
        assign_warehouses(cls.user, cls.warehouse)
        cls.company = Company.objects.create(name='Фирма выгрузки')
        parts = Spares.objects.bulk_create([Spares(name=f'Фильтр {index:03d}') for index in range(60)])
        Stock.objects.bulk_create([
            Stock(spare=part, warehouse=cls.warehouse, company=cls.company, actual_balance=index, price=2)
            for index, part in enumerate(parts)
        ])
        Stock.objects.create(spare=parts[0], warehouse=cls.other, company=cls.company, actual_balance=999, price=2)

    def workbook(self, params=None):
        """Читает выгрузку; клиент Django сам закрывает ответ при исчерпании потока."""
        response = self.client.get(reverse('spares:stock_export'), params or {})
        self.assertEqual(response.status_code, 200)
        # Повторный response.close() отправляет request_finished вне защиты клиента
        # и может закрыть PostgreSQL-соединение активного TestCase.
        content = b''.join(response.streaming_content)
        self.assertTrue(response.closed)
        return load_workbook(BytesIO(content))

    def test_full_export_keeps_filter_sort_and_ignores_html_pagination(self):
        """Проверяет все 60 строк отбора даже при переданной второй странице HTML."""
        self.client.force_login(self.user)
        book = self.workbook({'q': 'фильтр', 'warehouse': self.warehouse.pk, 'company': self.company.pk,
                              'sort': '-balance', 'page': 2, 'page_size': 25})
        self.assertEqual(book.active.max_row, 61)
        rows = list(book.active.values)
        self.assertEqual(rows[1][0], 'Фильтр 059')
        self.assertEqual(rows[1][7:9], (59, 2))
        self.assertEqual(rows[-1][0], 'Фильтр 000')
        book.close()

    def test_export_requires_permission_and_preserves_scope(self):
        """Проверяет вход, право просмотра и отсутствие остатков закрытого склада."""
        url = reverse('spares:stock_export')
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.user)
        book = self.workbook()
        self.assertEqual(book.active.max_row, 61)
        self.assertNotIn(self.other.name, {row[4] for row in list(book.active.values)[1:]})
        book.close()
        self.assertEqual(self.client.get(url, {'warehouse': self.other.pk}).status_code, 400)
        self.assertEqual(self.client.get(url, {'sort': 'invalid'}).status_code, 400)
        self.user.user_permissions.clear()
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_export_preserves_untrusted_names_as_text(self):
        """Сохраняет похожие на формулы названия и артикулы без выполнения формул Excel."""
        self.client.force_login(self.user)
        spare = Spares.objects.create(name='=1+2', sku='+CMD')
        Stock.objects.create(spare=spare, warehouse=self.warehouse, company=self.company)
        book = self.workbook({'q': '=1+2'})
        self.assertEqual(book.active['A2'].value, '=1+2')
        self.assertEqual(book.active['A2'].data_type, 's')
        self.assertEqual(book.active['B2'].data_type, 's')
        book.close()
