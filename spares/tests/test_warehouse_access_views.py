"""Независимые HTTP-проверки областей складов, агрегатов, выгрузок и роли директора."""

from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from spares.models import (
    Company, Contractors, InventoryCount, InventorySheet, Receipt, ReceiptInvoice, Spares, Stock,
    StockAdjustment, StockRequest, StockTransfer, WarehouseGroup, Warehouses, Workers, WriteOff,
)
from spares.warehouse_roles import READ_PERMISSIONS, WAREHOUSE_ROLES


class WarehouseAccessViewTests(TestCase):
    """Сравнивает доступный и чужой склад при одинаковых модельных правах пользователя."""

    @classmethod
    def setUpTestData(cls):
        """Подготовить контрастные суммы, документы и обычных сотрудников разных ролей."""
        users = get_user_model()
        cls.operator = users.objects.create_user('scope-http-operator', is_staff=True)
        cls.reviewer = users.objects.create_user('scope-http-reviewer')
        cls.unassigned = users.objects.create_user('scope-http-unassigned')
        cls.administrator = users.objects.create_user('scope-http-admin', is_staff=True)
        cls.director = users.objects.create_user('scope-http-director', is_staff=True)
        cls.grant(cls.operator, READ_PERMISSIONS | {'add_inventorycount'})
        cls.grant(cls.reviewer, READ_PERMISSIONS | {
            'approve_stockrequest', 'approve_inventorysheet', 'delete_receipt', 'delete_stocktransfer',
        })
        cls.grant(cls.unassigned, READ_PERMISSIONS)
        cls.grant(cls.administrator, READ_PERMISSIONS | {'manage_warehouse_users'})
        # Даже ранее выданные права записи не превращают директора в оператора.
        cls.grant(cls.director, READ_PERMISSIONS | {
            'change_stock', 'add_inventorycount', 'delete_receipt', 'approve_stockrequest',
        })
        director_role, _ = Group.objects.get_or_create(name=WAREHOUSE_ROLES['director'])
        cls.director.groups.add(director_role)
        cls.own_warehouse = Warehouses.objects.create(name='Доступный склад HTTP')
        cls.foreign_warehouse = Warehouses.objects.create(name='Закрытый склад HTTP')
        group = WarehouseGroup.objects.create(name='Ответственность HTTP')
        group.warehouses.add(cls.own_warehouse)
        group.responsible_users.add(cls.operator, cls.reviewer)
        cls.company = Company.objects.create(name='Фирма HTTP')
        cls.contractor = Contractors.objects.create(name='Поставщик HTTP')
        cls.worker = Workers.objects.create(name='Механик HTTP')
        cls.today = timezone.localdate()
        cls.month = cls.today.isoformat()[:7]
        cls.own = cls.make_warehouse_documents(cls.own_warehouse, 'Доступная позиция HTTP', 'HTTP-OWN', 3, 2)
        cls.foreign = cls.make_warehouse_documents(
            cls.foreign_warehouse, 'Закрытая позиция HTTP', 'HTTP-FOREIGN', 100, 99,
        )
        cls.transfer = StockTransfer.objects.create(
            spare=cls.own['spare'], company=cls.company, price=2, quantity=1, date=cls.today,
            from_warehouse=cls.own_warehouse, to_warehouse=cls.foreign_warehouse,
            actor=cls.administrator, actor_name=cls.administrator.username,
        )

    @classmethod
    def grant(cls, user, codenames):
        """Выдать только перечисленные модельные права, не назначая глобальный доступ."""
        user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='spares', codename__in=codenames,
        ))

    @classmethod
    def make_warehouse_documents(cls, warehouse, name, code, quantity, price):
        """Создать согласованные приход, расход и историю для одного из двух складов."""
        spare = Spares.objects.create(name=name, sku=code)
        invoice = ReceiptInvoice.objects.create(
            number=code, number_key=code.casefold(), date=cls.today, company=cls.company,
            contractor=cls.contractor, warehouse=warehouse, posted_by=cls.administrator,
            posted_by_name=cls.administrator.username,
        )
        receipt = Receipt.objects.create(
            invoice=invoice, invoice_number=code, contractor=cls.contractor, company=cls.company,
            spare=spare, warehouse=warehouse, quantity=quantity, price=price, date=cls.today,
        )
        writeoff = WriteOff.objects.create(
            worker=cls.worker, company=cls.company, spare=spare, warehouse=warehouse,
            quantity=1, price=price, date=cls.today,
        )
        stock = Stock.objects.get(spare=spare, warehouse=warehouse)
        count = InventoryCount.objects.create(
            stock=stock, stock_label=name, actor=cls.administrator, actor_name=cls.administrator.username,
            book_quantity=stock.actual_balance, counted_quantity=stock.actual_balance, note=name,
        )
        adjustment = StockAdjustment.objects.create(
            stock=stock, stock_label=name, actor=cls.administrator, actor_name=cls.administrator.username,
            before=stock.actual_balance, after=stock.actual_balance, reason=name,
        )
        sheet = InventorySheet.objects.create(
            warehouse=warehouse, created_by=cls.operator, created_by_name=cls.operator.username, note=name,
        )
        request = StockRequest.objects.create(
            kind=StockRequest.Kind.RECEIPT, title=name, created_by=cls.operator,
            created_by_name=cls.operator.username,
            payload={
                'warehouse': warehouse.pk, 'spare': spare.pk, 'quantity': '1', 'price': str(price),
                'date': cls.today.isoformat(), 'company': cls.company.pk, 'contractor': cls.contractor.pk,
            },
        )
        request.warehouses.add(warehouse)
        return {
            'spare': spare, 'stock': stock, 'receipt': receipt, 'writeoff': writeoff,
            'invoice': invoice, 'count': count, 'adjustment': adjustment, 'sheet': sheet, 'request': request,
        }

    def setUp(self):
        """Начинать каждый сценарий под обычным сотрудником одного склада."""
        self.client.force_login(self.operator)

    def assert_rows(self, response, key, expected):
        """Сверить не только HTML, но и полный набор строк, переданный представлением."""
        self.assertEqual(response.status_code, 200)
        self.assertEqual({item.pk for item in response.context[key]}, {item.pk for item in expected})
        self.assertNotContains(response, self.foreign['spare'].name)

    def workbook_rows(self, response, sheet_name):
        """Прочитать реальную потоковую выгрузку без сохранения пользовательских файлов."""
        self.assertEqual(response.status_code, 200)
        # Клиент закрывает ответ при исчерпании потока с защитой тестовой транзакции.
        content = b''.join(response.streaming_content)
        self.assertTrue(response.closed)
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
        try:
            return list(workbook[sheet_name].values)
        finally:
            workbook.close()

    def test_stock_rows_counts_choices_and_direct_card_are_scoped(self):
        """Не раскрывать чужие строки, счётчики, названия складов и карточки по прямому ID."""
        response = self.client.get(reverse('spares:stock_report'))
        self.assert_rows(response, 'report_data', [self.own['stock']])
        self.assertEqual(response.context['counts'], {'matches': 1, 'discrepancies': 0, 'unavailable': 0})
        self.assertEqual(
            set(response.context['form'].fields['warehouse'].queryset.values_list('pk', flat=True)),
            {self.own_warehouse.pk},
        )
        self.assertNotContains(response, self.foreign_warehouse.name)
        self.assertEqual(self.client.get(reverse('spares:stock_card', args=[self.foreign['stock'].pk])).status_code, 404)
        selected = self.client.get(reverse('spares:stock_report'), {'warehouse': self.foreign_warehouse.pk})
        self.assert_rows(selected, 'report_data', [])
        self.assertEqual(selected.context['counts']['matches'], 0)

    def test_document_and_history_lists_and_details_have_no_foreign_rows(self):
        """Ограничивать журналы и прямые ссылки даже при полном наборе прав просмотра."""
        for route, context_key, record in (
            ('operations:receipts', 'entries', 'receipt'), ('operations:writeoffs', 'entries', 'writeoff'),
            ('invoices:list', 'invoices', 'invoice'), ('inventory:list', 'entries', 'count'),
            ('spares:stock_adjustments', 'entries', 'adjustment'), ('inventory_sheets:list', 'sheets', 'sheet'),
            ('stock_requests:list', 'stock_requests', 'request'),
        ):
            with self.subTest(route=route):
                self.assert_rows(self.client.get(reverse(route)), context_key, [self.own[record]])
        for route, record in (
            ('invoices:detail', 'invoice'), ('inventory_sheets:detail', 'sheet'),
            ('stock_requests:detail', 'request'),
        ):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(route, args=[self.foreign[record].pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('inventory:add', args=[self.foreign['stock'].pk])).status_code, 404)
        selected = self.client.get(reverse('spares:stock_adjustments'), {'entry': self.foreign['adjustment'].pk})
        self.assert_rows(selected, 'entries', [])

    def test_analytics_annual_turnover_and_dashboard_totals_exclude_foreign_data(self):
        """Не включать чужие документы в агрегаты, даже когда фильтр склада не выбран."""
        analytics = self.client.get(reverse('spares:analytics'), {'start': self.month, 'end': self.month})
        self.assertEqual(analytics.context['receipts'], {'amount': Decimal('6.00'), 'count': 1})
        self.assertEqual(analytics.context['writeoffs'], {'amount': Decimal('2.00'), 'count': 1})
        self.assertEqual(analytics.context['stock']['positions'], 1)
        self.assertEqual([row['id'] for row in analytics.context['warehouses']], [self.own_warehouse.pk])
        self.assertNotContains(analytics, self.foreign['spare'].name)
        annual = self.client.get(reverse('spares:income_outcome_report'))
        self.assertEqual(annual.context['income_total'], Decimal('6.00'))
        self.assertEqual(annual.context['outcome_total'], Decimal('2.00'))
        turnover = self.client.get(reverse('spares:turnover'), {'start': self.month, 'end': self.month})
        self.assertEqual(turnover.context['receipts_total'], Decimal('6.00'))
        self.assertEqual(turnover.context['writeoffs_total'], Decimal('2.00'))
        self.assertEqual([row['spare_id'] for row in turnover.context['rows']], [self.own['spare'].pk])
        dashboard = self.client.get(reverse('spares:warehouse_main'))
        self.assertEqual(dashboard.context['stock_summary']['positions'], 1)
        self.assertEqual(dashboard.context['receipt_count'], 1)
        self.assertEqual(dashboard.context['writeoff_count'], 1)
        self.assertEqual(dashboard.context['pending_stock_requests'], 1)

    def test_exports_match_scope_and_reject_foreign_warehouse_parameter(self):
        """Сверить содержимое XLSX, а не только право на адрес выгрузки."""
        params = {'start': self.month, 'end': self.month}
        stock_rows = self.workbook_rows(self.client.get(reverse('spares:stock_export')), 'Остатки')
        self.assertEqual(len(stock_rows), 2)
        self.assertEqual(stock_rows[1][0], self.own['spare'].name)
        turnover_rows = self.workbook_rows(
            self.client.get(reverse('spares:turnover_export'), params), 'Оборот',
        )
        self.assertEqual(len(turnover_rows), 2)
        self.assertEqual(turnover_rows[1][0], self.own['spare'].name)
        self.assertEqual((turnover_rows[1][5], turnover_rows[1][6]), (6, 2))
        for route in ('spares:stock_export', 'spares:turnover_export'):
            with self.subTest(route=route):
                response = self.client.get(reverse(route), params | {'warehouse': self.foreign_warehouse.pk})
                self.assertEqual(response.status_code, 400)

    def test_foreign_report_filters_do_not_produce_foreign_aggregates(self):
        """Подставленный номер склада не открывает итоги через отдельную форму отчёта."""
        params = {'start': self.month, 'end': self.month, 'warehouse': self.foreign_warehouse.pk}
        for route in ('spares:analytics', 'spares:income_outcome_report', 'spares:turnover'):
            with self.subTest(route=route):
                response = self.client.get(reverse(route), params)
                self.assertIn(response.status_code, (200, 403, 404))
                if response.status_code != 200:
                    continue
                self.assertTrue(response.context['form'].errors)
                self.assertNotContains(response, self.foreign['spare'].name)
                for key in ('income_total', 'outcome_total', 'receipts_total', 'writeoffs_total'):
                    self.assertIn(response.context.get(key), (None, Decimal('0.00')))
                self.assertFalse(response.context.get('rows'))
                self.assertFalse(response.context.get('receipts'))

    def test_unassigned_employee_has_empty_lists_and_zero_aggregates(self):
        """Отсутствие назначения означает пустую область, даже при модельных правах."""
        self.client.force_login(self.unassigned)
        stock = self.client.get(reverse('spares:stock_report'))
        self.assert_rows(stock, 'report_data', [])
        self.assertEqual(stock.context['counts']['matches'], 0)
        self.assertFalse(stock.context['form'].fields['warehouse'].queryset.exists())
        self.assert_rows(self.client.get(reverse('invoices:list')), 'invoices', [])
        analytics = self.client.get(reverse('spares:analytics'), {'start': self.month, 'end': self.month})
        self.assertEqual(analytics.context['receipts'], {'amount': Decimal('0.00'), 'count': 0})
        self.assertEqual(analytics.context['stock']['positions'], 0)
        self.assertEqual(self.client.get(reverse('spares:stock_card', args=[self.own['stock'].pk])).status_code, 404)

    def test_director_and_management_administrator_read_all_warehouses(self):
        """Глобальный просмотр не требует искусственного назначения ко всем складам."""
        for user in (self.director, self.administrator):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(reverse('spares:stock_report'))
                self.assertEqual({item.pk for item in response.context['report_data']}, {
                    self.own['stock'].pk, self.foreign['stock'].pk,
                })
                self.assertEqual(response.context['counts']['matches'], 2)
                self.assertEqual(self.client.get(reverse('invoices:detail', args=[self.foreign['invoice'].pk])).status_code, 200)
        self.client.force_login(self.director)
        with self.subTest(section='pending-sheets'):
            sheets = self.client.get(reverse('inventory_sheets:list'))
            self.assertEqual({sheet.pk for sheet in sheets.context['sheets']}, {self.own['sheet'].pk, self.foreign['sheet'].pk})
        with self.subTest(section='request-with-legacy-approval-permission'):
            request = self.client.get(reverse('stock_requests:detail', args=[self.foreign['request'].pk]))
            self.assertEqual(request.status_code, 200)
            self.assertFalse(request.context['can_review'])

    def test_reviewer_permissions_do_not_expand_the_assigned_warehouse_scope(self):
        """Согласующий видит очередь своего склада, а прямой ID не даёт чужих полномочий."""
        self.client.force_login(self.reviewer)
        for route, context_key, record in (
            ('stock_requests:list', 'stock_requests', 'request'),
            ('invoices:list', 'invoices', 'invoice'),
            ('inventory_sheets:list', 'sheets', 'sheet'),
        ):
            with self.subTest(route=route):
                self.assert_rows(self.client.get(reverse(route)), context_key, [self.own[record]])
        for route, record, data in (
            ('stock_requests:approve', 'request', {}),
            ('operations:receipt_cancel', 'receipt', {'reason': 'Чужая накладная'}),
            ('inventory_sheets:approve', 'sheet', {'decision': 'approve'}),
            ('inventory_sheets:approve', 'sheet', {'decision': 'invalid'}),
        ):
            with self.subTest(route=route):
                denied = self.client.post(reverse(route, args=[self.foreign[record].pk]), data)
                self.assertIn(denied.status_code, (403, 404))

    def test_director_write_and_admin_bypass_remain_forbidden_with_legacy_permissions(self):
        """Не допускать запись директора и вход ограниченного staff через административную панель."""
        self.client.force_login(self.director)
        before = list(Stock.objects.order_by('pk').values())
        for route, pk, data in (
            ('catalog:stock-edit', self.own['stock'].pk, {'actual_balance': '0', 'reason': 'Попытка записи'}),
            ('inventory:add', self.own['stock'].pk, {'counted_quantity': '0'}),
            ('operations:receipt_cancel', self.own['receipt'].pk, {'reason': 'Попытка отмены'}),
            ('stock_requests:approve', self.foreign['request'].pk, {}),
        ):
            with self.subTest(route=route):
                self.assertEqual(self.client.post(reverse(route, args=[pk]), data).status_code, 403)
        self.assertEqual(list(Stock.objects.order_by('pk').values()), before)
        for user in (self.director, self.operator):
            self.client.force_login(user)
            with self.subTest(user=user.username):
                self.assertEqual(self.client.get(reverse('admin:index')).status_code, 403)
        self.client.force_login(self.administrator)
        self.assertEqual(self.client.get(reverse('admin:index')).status_code, 200)

    def test_transfer_read_accepts_one_end_but_write_requires_both_ends(self):
        """Видеть связанную со своим складом перевозку разрешено без права менять чужой склад."""
        self.client.force_login(self.reviewer)
        response = self.client.get(reverse('transfers:detail', args=[self.transfer.pk]))
        self.assertEqual(response.status_code, 200)
        before = list(Stock.objects.order_by('pk').values())
        denied = self.client.post(reverse('transfers:cancel', args=[self.transfer.pk]), {'reason': 'Отмена'})
        self.assertIn(denied.status_code, (403, 404))
        self.transfer.refresh_from_db()
        self.assertIsNone(self.transfer.cancelled_at)
        self.assertEqual(list(Stock.objects.order_by('pk').values()), before)
