"""Проверки складских областей на границе очереди и прямых сервисов проведения."""

from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from spares.inventory_sheet_services import review_inventory_sheet, submit_inventory_sheet
from spares.inventory_counts import record_inventory_count
from spares.invoice_services import cancel_receipt_invoice, post_receipt_invoice
from spares.models import Company, Contractors, MeasureMeasurement, Receipt, Spares, Stock, WarehouseGroup, Warehouses
from spares.request_models import StockRequest
from spares.request_operations import apply_request, extract_payload_warehouse_ids
from spares.request_services import approve_stock_request, reject_stock_request, submit_stock_request
from spares.stock_adjustments import save_manual_stock
from spares.transfer_models import StockTransfer, cancel_transfer, post_transfer
from spares.validators import require_operation_actor
from spares.warehouse_roles import WAREHOUSE_ROLES


class WarehouseServiceScopeTests(TestCase):
    """Доказывает отказ без побочных записей при отсутствующем или отозванном складском доступе."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт два склада, ограниченных сотрудников и системного автора контрольных документов."""
        call_command('configure_warehouse_roles', stdout=StringIO())
        cls.roles = {key: Group.objects.get(name=name) for key, name in WAREHOUSE_ROLES.items()}
        users = get_user_model().objects
        cls.operator = users.create_user(username='scope-operator')
        cls.operator.groups.add(cls.roles['operator'])
        cls.reviewer = users.create_user(username='scope-reviewer')
        cls.reviewer.groups.add(cls.roles['reviewer'])
        cls.director = users.create_user(username='scope-director')
        cls.director.groups.add(cls.roles['director'])
        cls.director.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='spares', codename__in=(
                'add_stockrequest', 'approve_stockrequest', 'approve_inventorysheet', 'change_stock',
            ),
        ))
        cls.root = users.create_superuser(username='scope-root')
        cls.first = Warehouses.objects.create(name='Разрешённый склад')
        cls.second = Warehouses.objects.create(name='Закрытый склад')
        cls.scope = WarehouseGroup.objects.create(name='Доступ к первому складу')
        cls.scope.warehouses.add(cls.first)
        cls.scope.responsible_users.add(cls.operator, cls.reviewer)
        cls.company = Company.objects.create(name='Фирма')
        cls.supplier = Contractors.objects.create(name='Поставщик')
        cls.spare = Spares.objects.create(name='Деталь')
        cls.measure = MeasureMeasurement.objects.create(name='шт')
        cls.stock = Stock.objects.create(
            spare=cls.spare, measure=cls.measure, company=cls.company,
            warehouse=cls.first, price=10, actual_balance=20,
        )
        cls.hidden_stock = Stock.objects.create(
            spare=cls.spare, measure=cls.measure, company=cls.company,
            warehouse=cls.second, price=10, actual_balance=20,
        )

    def receipt_payload(self, warehouse=None):
        """Возвращает достаточный для повторной проверки снимок прихода."""
        return {
            'warehouse': (warehouse or self.first).pk, 'spare': self.spare.pk,
            'measure': self.measure.pk, 'company': self.company.pk, 'contractor': self.supplier.pk,
            'date': timezone.localdate().isoformat(), 'quantity': '2.00', 'price': '10.00',
            'invoice_number': 'scope-receipt',
        }

    def invoice_data(self, warehouse=None):
        """Возвращает реквизиты прямого сервиса накладной."""
        return {
            'number': 'scope-invoice', 'date': timezone.localdate(), 'company': self.company,
            'contractor': self.supplier, 'warehouse': warehouse or self.first,
        }, [{'spare': self.spare, 'measure': self.measure, 'quantity': 2, 'price': 10}]

    def test_submit_records_canonical_scopes_and_denies_foreign_payload_before_creation(self):
        """Канонический склад сохраняется с заявкой, а чужие реквизиты не попадают в очередь."""
        request = submit_stock_request('receipt', self.receipt_payload(), actor=self.operator, title='Приход')
        self.assertEqual(set(request.warehouses.all()), {self.first})
        with self.assertRaises(PermissionDenied):
            submit_stock_request('receipt', self.receipt_payload(self.second), actor=self.operator, title='Чужой приход')
        with self.assertRaises(PermissionDenied):
            submit_stock_request('transfer', {
                'source': self.stock.pk, 'destination': self.second.pk,
            }, actor=self.operator, title='Чужое назначение')
        self.assertEqual(StockRequest.objects.count(), 1)

    @patch('spares.request_operations.apply_request')
    def test_revoked_scope_blocks_approve_and_reject_even_with_cached_role(self, apply):
        """Наличие права согласования не заменяет актуальную ответственность за склад."""
        request = submit_stock_request('receipt', self.receipt_payload(), actor=self.operator, title='Ожидает')
        self.assertTrue(self.reviewer.has_perm('spares.approve_stockrequest'))
        self.scope.responsible_users.remove(self.reviewer)
        for action in (
            lambda: approve_stock_request(request.pk, actor=self.reviewer),
            lambda: reject_stock_request(request.pk, actor=self.reviewer, reason='Отказ'),
        ):
            with self.assertRaises(PermissionDenied):
                action()
        apply.assert_not_called()
        request.refresh_from_db()
        self.assertEqual(request.status, StockRequest.Status.PENDING)

    def test_request_apply_rechecks_payload_scope_before_form_validation(self):
        """Подмена склада в сохранённом снимке не позволяет провести чужой приход."""
        request = submit_stock_request('receipt', self.receipt_payload(), actor=self.operator, title='Ожидает')
        request.payload['warehouse'] = self.second.pk
        request.save(update_fields=['payload'])
        with self.assertRaises(PermissionDenied):
            approve_stock_request(request.pk, actor=self.reviewer)
        request.refresh_from_db()
        self.assertEqual(request.status, StockRequest.Status.PENDING)
        self.hidden_stock.refresh_from_db()
        self.assertEqual(self.hidden_stock.actual_balance, 20)

    def test_transfer_post_and_cancel_require_both_warehouses(self):
        """Один доступный конец перемещения не разрешает изменять второй склад."""
        values = {'source': self.stock, 'destination': self.second, 'quantity': 2, 'date': timezone.localdate()}
        with self.assertRaises(PermissionDenied):
            post_transfer(actor=self.operator, **values)
        self.assertFalse(StockTransfer.objects.exists())
        transfer = post_transfer(actor=self.root, **values)
        with self.assertRaises(PermissionDenied):
            cancel_transfer(transfer, actor=self.operator, reason='Недоступный второй склад')
        transfer.refresh_from_db()
        self.assertIsNone(transfer.cancelled_at)
        self.scope.warehouses.add(self.second)
        cancel_transfer(transfer, actor=self.operator, reason='Оба склада теперь разрешены')
        self.stock.refresh_from_db()
        self.hidden_stock.refresh_from_db()
        self.assertEqual((self.stock.actual_balance, self.hidden_stock.actual_balance), (20, 20))

    def test_invoice_adjustment_and_inventory_services_reject_foreign_warehouse(self):
        """Прямые вызовы сервисов не обходят границы складской ответственности."""
        header, lines = self.invoice_data(self.second)
        with self.assertRaises(PermissionDenied):
            post_receipt_invoice(actor=self.operator, header=header, lines=lines)
        invoice = post_receipt_invoice(actor=self.root, header=header, lines=lines)
        with self.assertRaises(PermissionDenied):
            cancel_receipt_invoice(pk=invoice.pk, actor=self.operator, reason='Чужой склад')
        with self.assertRaises(PermissionDenied):
            save_manual_stock(self.hidden_stock, actor=self.operator, reason='Даже без изменения количества')
        with self.assertRaises(PermissionDenied):
            submit_inventory_sheet(warehouse=self.second, actor=self.operator, entries=[(self.hidden_stock, 19)])
        with self.assertRaises(PermissionDenied):
            record_inventory_count(self.hidden_stock, actor=self.operator, counted_quantity=19)
        sheet = submit_inventory_sheet(warehouse=self.first, actor=self.operator, entries=[(self.stock, 19)])
        self.scope.responsible_users.remove(self.reviewer)
        with self.assertRaises(PermissionDenied):
            review_inventory_sheet(sheet, actor=self.reviewer, approve=False, note='Чужой склад')
        self.assertEqual(sheet.status, sheet.Status.PENDING)
        invoice.refresh_from_db()
        self.assertIsNone(invoice.cancelled_at)

    def test_director_with_legacy_write_permissions_cannot_call_write_services(self):
        """Старые прямые права не превращают директорскую роль в роль проведения."""
        header, lines = self.invoice_data()
        for action in (
            lambda: submit_stock_request('receipt', self.receipt_payload(), actor=self.director, title='Запрещено'),
            lambda: apply_request('receipt', self.receipt_payload(), self.director),
            lambda: save_manual_stock(self.stock, actor=self.director, reason='Без изменения количества'),
            lambda: post_receipt_invoice(actor=self.director, header=header, lines=lines),
            lambda: post_transfer(source=self.stock, destination=self.second, quantity=1,
                                  date=timezone.localdate(), actor=self.director),
            lambda: submit_inventory_sheet(warehouse=self.first, actor=self.director, entries=[(self.stock, 19)]),
            lambda: record_inventory_count(self.stock, actor=self.director, counted_quantity=19),
        ):
            with self.assertRaises(PermissionDenied):
                action()
        self.assertFalse(StockRequest.objects.exists())
        self.assertFalse(StockTransfer.objects.exists())
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.actual_balance, 20)

    def test_actor_guard_discards_cached_admin_privileges_after_director_assignment(self):
        """Прямые модельные операции проверяют текущую роль даже при старом кеше администратора."""
        stale = get_user_model().objects.create_user(username='previous-admin')
        stale.groups.add(self.roles['admin'])
        self.assertTrue(stale.has_perm('spares.manage_warehouse_users'))
        stale.groups.set([self.roles['director']])
        with self.assertRaises(PermissionDenied):
            require_operation_actor(stale, 'Нужен автор.')

    def test_direct_document_cancel_rechecks_actual_warehouse_and_current_actor_scope(self):
        """Прямая отмена не обходит складскую область через чужой документ или старый кеш администратора."""
        receipt = Receipt.objects.create(
            spare=self.spare, measure=self.measure, company=self.company,
            warehouse=self.second, price=10, quantity=2, date=timezone.localdate(),
            contractor=self.supplier, invoice_number='foreign-cancellation',
        )
        stale = get_user_model().objects.create_user(username='downgraded-admin')
        stale.groups.add(self.roles['admin'])
        self.assertTrue(stale.has_perm('spares.manage_warehouse_users'))
        stale.groups.set([self.roles['operator']])
        self.scope.responsible_users.add(stale)
        for actor in (self.operator, stale, self.director):
            with self.subTest(actor=actor.username), self.assertRaises(PermissionDenied):
                receipt.cancel(actor=actor, reason='Недоступный склад')
        receipt.refresh_from_db()
        self.hidden_stock.refresh_from_db()
        self.assertIsNone(receipt.cancelled_at)
        self.assertEqual(self.hidden_stock.actual_balance, 22)
        receipt.cancel(actor=self.root, reason='Разрешённая системная отмена')
        self.hidden_stock.refresh_from_db()
        self.assertEqual(self.hidden_stock.actual_balance, 20)

    def test_scope_extraction_and_historical_backfill_cover_all_request_kinds(self):
        """Миграция и текущий разбор одинаково определяют склады и изолируют повреждённые снимки."""
        cases = (
            ('receipt', {'warehouse': self.first.pk}, {self.first.pk}),
            ('receipt_invoice', {'header': {'warehouse': str(self.second.pk)}}, {self.second.pk}),
            ('writeoff', {'spares_list': self.stock.pk}, {self.first.pk}),
            ('transfer', {'source': self.stock.pk, 'destination': self.second.pk}, {self.first.pk, self.second.pk}),
            ('transfer', {'source': self.stock.pk, 'destination': 'broken'}, set()),
            ('receipt', {'warehouse': True}, set()),
            ('receipt', [], set()),
        )
        created = []
        for index, (kind, payload, expected) in enumerate(cases):
            self.assertEqual(extract_payload_warehouse_ids(kind, payload), expected)
            request = StockRequest.objects.create(kind=kind, payload=payload, title=f'История {index}', created_by_name='old')
            created.append((request, expected))
        migration = import_module('spares.migrations.0046_request_warehouse_scopes')
        migration.backfill_request_scopes(apps, SimpleNamespace(connection=connection))
        for request, expected in created:
            self.assertEqual(set(request.warehouses.values_list('pk', flat=True)), expected)
