"""Проверка ограниченной SQL-выборки и навигации по большим складским спискам."""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from spares.models import Company, Contractors, Receipt, SpareCategory, Spares, Stock, Warehouses


class WarehousePaginationTests(TestCase):
    """Проверяет весь набор фильтров, границы страниц и размер ответа при росте склада."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт несколько страниц позиций с известным глобальным порядком остатков."""
        cls.user = get_user_model().objects.create_superuser('pagination-admin', password='test-password')
        cls.company = Company.objects.create(name='Фирма пагинации')
        cls.warehouse = Warehouses.objects.create(name='Склад пагинации')
        category = SpareCategory.objects.create(name='Категория страниц', code='pagination-test')
        cls.parts = Spares.objects.bulk_create([
            Spares(name=f'Тест {index:04d}', category=category) for index in range(200)
        ])
        Stock.objects.bulk_create([
            Stock(spare=part, company=cls.company, warehouse=cls.warehouse, actual_balance=index)
            for index, part in enumerate(cls.parts)
        ])

    def setUp(self):
        """Входит с глобальным доступом для проверки пагинации независимо от складских ролей."""
        self.client.force_login(self.user)
        self.url = reverse('spares:stock_report')

    def test_stock_is_sliced_in_sql_and_page_size_is_bounded(self):
        """Проверяет SQL LIMIT вместо загрузки всего склада и запрет произвольного размера."""
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url)
        self.assertEqual(len(response.context['report_data']), 25)
        self.assertEqual(response.context['counts']['matches'], 200)
        stock_reads = [query['sql'] for query in queries if query['sql'].startswith('SELECT "spares_stock"."id"')]
        self.assertTrue(stock_reads)
        self.assertTrue(all('LIMIT 25' in query for query in stock_reads))
        category_reads = [query['sql'] for query in queries
                          if 'FROM "spares_sparecategory"' in query['sql'] and 'WHERE' in query['sql']]
        self.assertLessEqual(len(category_reads), 1, 'Категории строк должны загружаться вместе с остатками.')
        self.assertContains(response, 'Показано 1–25 из 200')
        self.assertNotContains(response, self.parts[25].name)
        for size, expected in (('50', 50), ('100', 100), ('1000000', 25), ('-1', 25), ('all', 25)):
            with self.subTest(size=size):
                response = self.client.get(self.url, {'page_size': size})
                self.assertEqual(len(response.context['report_data']), expected)

    def test_filtered_sort_is_global_and_links_keep_all_parameters(self):
        """Проверяет глобальную сортировку до среза и сохранение поиска, области и размера страницы."""
        params = {'q': 'Тест', 'company': self.company.pk, 'warehouse': self.warehouse.pk,
                  'sort': '-balance', 'page_size': 50, 'page': 2}
        response = self.client.get(self.url, params)
        rows = list(response.context['report_data'])
        self.assertEqual([row.actual_balance for row in rows], list(range(149, 99, -1)))
        self.assertEqual(response.context['page_obj'].number, 2)
        for parameter in ('q=%D0%A2%D0%B5%D1%81%D1%82', f'company={self.company.pk}',
                          f'warehouse={self.warehouse.pk}', 'sort=-balance', 'page_size=50', 'page=3'):
            self.assertContains(response, parameter)
        self.assertContains(response, 'aria-label="Последняя страница"')
        self.assertContains(response, 'name="sort" value="-balance"')
        self.assertContains(response, 'name="q" value="Тест"')

    def test_bad_and_stale_page_links_recover_without_404(self):
        """Проверяет ошибки URL и устаревшие номера после изменения фильтра."""
        for value, expected in (('bad', 1), ('0', 1), ('-1', 1), ('9' * 5000, 1), ('99999', 8), ('last', 8)):
            with self.subTest(page=value[:20]):
                response = self.client.get(self.url, {'page': value})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['page_obj'].number, expected)
        empty = self.client.get(self.url, {'q': 'Отсутствует', 'page': 9999})
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.context['page_obj'].number, 1)
        self.assertContains(empty, 'Подходящих позиций нет')

    def test_render_cost_stays_bounded_when_stock_grows(self):
        """Проверяет отсутствие роста SQL-запросов и HTML при увеличении списка на тысячу строк."""
        with CaptureQueriesContext(connection) as before:
            first = self.client.get(self.url)
        parts = Spares.objects.bulk_create([Spares(name=f'Ящик {index:04d}') for index in range(1000)])
        Stock.objects.bulk_create([
            Stock(spare=part, company=self.company, warehouse=self.warehouse) for part in parts
        ])
        with CaptureQueriesContext(connection) as after:
            second = self.client.get(self.url)
        self.assertEqual(len(second.context['report_data']), 25)
        self.assertEqual(second.context['counts']['matches'], 1200)
        self.assertLessEqual(len(after), len(before) + 1)
        self.assertLess(abs(len(second.content) - len(first.content)), 1500)

    def test_report_totals_cover_all_pages_and_filters_survive_navigation(self):
        """Проверяет полные итоги отчёта при загрузке только одной страницы документов."""
        contractor = Contractors.objects.create(name='Поставщик страниц')
        for index in range(33):
            Receipt.objects.create(
                spare=self.parts[0], company=self.company, warehouse=self.warehouse,
                contractor=contractor, invoice_number=f'PAGE-{index}', date=date(2024, 2, 1),
                price=Decimal('2.50'), quantity=1,
            )
        response = self.client.get(reverse('spares:contractor_report'), {
            'contractors': contractor.pk, 'start-date': '2024-02', 'end-date': '2024-02', 'page': 2,
        })
        self.assertEqual(len(response.context['report_data']), 8)
        self.assertEqual(response.context['entry_count'], 33)
        self.assertEqual(response.context['total_amount'], Decimal('82.50'))
        self.assertContains(response, 'start-date=2024-02')
        self.assertContains(response, 'end-date=2024-02')
        self.assertContains(response, 'текущую страницу документов')

    def test_sidebar_has_direct_routes_and_mobile_menu(self):
        """Проверяет ссылки меню, активное состояние и мобильный элемент открытия панели."""
        response = self.client.get(self.url)
        self.assertContains(response, 'class="offcanvas-lg offcanvas-start warehouse-sidebar"')
        self.assertContains(response, 'aria-controls="warehouse-nav"')
        self.assertContains(response, reverse('warehouse_admin:groups'))
        self.assertContains(response, 'aria-current="page">Остатки')
        self.client.logout()
        login = self.client.get(reverse('spares:login'))
        self.assertNotContains(login, 'id="warehouse-nav"')
