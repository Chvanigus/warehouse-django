"""Проверка поиска больших справочников и ограничения вариантов в HTML форм."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from spares.forms import OperationWriteOffForm, StockForm
from spares.invoice_forms import InvoiceLineForm
from spares.models import Company, Spares, Stock, WarehouseGroup, Warehouses
from spares.transfer_forms import TransferForm


class WarehouseLookupTests(TestCase):
    """Проверяет пагинацию поиска, доступ по складам и неизменную валидацию форм."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт много позиций одного склада и недоступную позицию другого склада."""
        cls.admin = get_user_model().objects.create_superuser('lookup-admin', password='test-password')
        cls.reader = get_user_model().objects.create_user('lookup-reader')
        cls.reader.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='spares', codename__in=('view_stock', 'view_spares'),
        ))
        cls.warehouse = Warehouses.objects.create(name='Доступный склад')
        cls.other = Warehouses.objects.create(name='Закрытый склад')
        group = WarehouseGroup.objects.create(name='Группа поиска')
        group.warehouses.add(cls.warehouse)
        group.responsible_users.add(cls.reader)
        company = Company.objects.create(name='Фирма')
        cls.parts = Spares.objects.bulk_create([Spares(name=f'Фильтр [{index:03d}]', sku=f'LOOK-{index:03d}')
                                              for index in range(80)])
        cls.stocks = Stock.objects.bulk_create([
            Stock(spare=part, company=company, warehouse=cls.warehouse, actual_balance=10, price=2)
            for part in cls.parts
        ])
        cls.hidden = Stock.objects.create(
            spare=cls.parts[0], company=company, warehouse=cls.other, actual_balance=10, price=3,
        )

    def test_lookup_is_bounded_and_paginates_literal_search(self):
        """Проверяет порции по 25 результатов и буквальный поиск русских названий и артикулов."""
        self.client.force_login(self.admin)
        for route in ('lookups:stock', 'lookups:spares'):
            with self.subTest(route=route):
                first = self.client.get(reverse(route), {'q': 'фильтр'}).json()
                second = self.client.get(reverse(route), {'q': 'фильтр', 'page': 2}).json()
                self.assertEqual(len(first['results']), 25)
                self.assertTrue(first['more'])
                self.assertFalse({item['id'] for item in first['results']} & {item['id'] for item in second['results']})
                exact = self.client.get(reverse(route), {'q': '[079]'}).json()
                self.assertEqual(len(exact['results']), 1)
                self.assertFalse(exact['more'])
                self.assertEqual(len(self.client.get(reverse(route), {'q': 'look-079'}).json()['results']), 1)

    def test_stock_lookup_enforces_permission_and_warehouse_scope(self):
        """Проверяет отсутствие утечки чужого склада и запрет доступа без просмотра остатков."""
        url = reverse('lookups:stock')
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.reader)
        response = self.client.get(url, {'q': '[000]'}).json()
        self.assertEqual([item['id'] for item in response['results']], [self.stocks[0].pk])
        self.assertEqual(response['results'][0]['available'], '10.00')
        self.assertEqual(response['results'][0]['price'], '2.00')
        self.reader.user_permissions.clear()
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_forms_render_only_selected_large_choices(self):
        """Проверяет размер списка вариантов при открытии формы и после ошибочной отправки."""
        for form, field in ((OperationWriteOffForm(), 'spares_list'), (TransferForm(), 'source'),
                            (InvoiceLineForm(), 'spare'), (StockForm(), 'spare')):
            with self.subTest(form=type(form).__name__):
                html = str(form[field])
                self.assertEqual(html.count('<option'), 1)
                self.assertIn('data-lookup-url=', html)
        selected = OperationWriteOffForm(data={'spares_list': self.stocks[0].pk})
        selected.is_valid()
        html = str(selected['spares_list'])
        self.assertEqual(html.count('<option'), 2)
        self.assertIn('data-balance="10.00"', html)
        self.assertNotIn(self.parts[1].name, html)
        invalid = InvoiceLineForm(data={'spare': '999999999', 'quantity': 1, 'price': 2})
        self.assertFalse(invalid.is_valid())
        self.assertIn('spare', invalid.errors)

    def test_invoice_editor_includes_remote_search_assets(self):
        """Проверяет подключение поиска и повторной инициализации добавляемых строк накладной."""
        self.client.force_login(self.admin)
        response = self.client.get(reverse('invoices:add'))
        self.assertContains(response, 'js/pages/warehouse-choice.js')
        self.assertContains(response, 'data-lookup-url="/lookups/spares/"')
        self.assertNotContains(response, self.parts[-1].name)
