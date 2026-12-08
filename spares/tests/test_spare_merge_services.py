"""Проверки объединения ссылок без потери складских ID, количеств и истории."""

from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from spares.inventory_counts import record_inventory_count
from spares.inventory_sheet_services import submit_inventory_sheet
from spares.merge_models import SpareMergeAudit
from spares.models import (
    Company, Contractors, MeasureMeasurement, Movement, Receipt, SpareCategory, Spares,
    Stock, StockMinimum, WarehouseGroup, Warehouses, Workers, WriteOff,
)
from spares.request_models import StockRequest
from spares.request_operations import apply_request
from spares.request_services import submit_stock_request
from spares.spare_merge_services import merge_spares, preview_from_confirmation, preview_spare_merge
from spares.tests.spare_fixtures import legacy_spare
from spares.transfer_models import StockTransfer, post_transfer
from spares.warehouse_roles import WAREHOUSE_ROLES


class SpareMergeServiceTests(TestCase):
    """Проверяет полномочия, совместимость, повторный контроль снимка и атомарность объединения."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт две различимые партии одной детали и ограниченного проверяющего."""
        call_command('configure_warehouse_roles', stdout=StringIO())
        cls.roles = {key: Group.objects.get(name=value) for key, value in WAREHOUSE_ROLES.items()}
        cls.reviewer = get_user_model().objects.create_user('merge-reviewer')
        cls.reviewer.groups.add(cls.roles['reviewer'])
        cls.operator = get_user_model().objects.create_user('merge-operator')
        cls.operator.groups.add(cls.roles['operator'])
        cls.root = get_user_model().objects.create_superuser('merge-root')
        cls.director = get_user_model().objects.create_user('merge-director')
        cls.director.groups.add(cls.roles['director'])
        cls.director.user_permissions.add(Permission.objects.get(codename='merge_spares', content_type__app_label='spares'))
        cls.category = SpareCategory.objects.get(code='filters')
        cls.target = Spares.objects.create(
            name='Фильтр масла основной', category=cls.category, category_source='manual', category_needs_review=False,
        )
        cls.source = Spares.objects.create(
            name='Фильтр масла старое имя', sku='OLD-77', category=cls.category,
            category_source='manual', category_needs_review=False,
        )
        cls.first = Warehouses.objects.create(name='Склад объединения')
        cls.second = Warehouses.objects.create(name='Второй склад объединения')
        cls.scope = WarehouseGroup.objects.create(name='Область объединения')
        cls.scope.warehouses.add(cls.first, cls.second)
        cls.scope.responsible_users.add(cls.reviewer, cls.operator)
        cls.company = Company.objects.create(name='Фирма объединения')
        cls.measure = MeasureMeasurement.objects.create(name='шт объединения')
        cls.contractor = Contractors.objects.create(name='Поставщик объединения')
        cls.worker = Workers.objects.create(name='Работник объединения')
        cls.target_stock = Stock.objects.create(
            spare=cls.target, warehouse=cls.first, company=cls.company, measure=cls.measure,
            price=10, actual_balance=10,
        )
        cls.source_stock = Stock.objects.create(
            spare=cls.source, warehouse=cls.first, company=cls.company, measure=cls.measure,
            price=20, actual_balance=20,
        )

    def preview(self, **kwargs):
        """Открывает проверенный предпросмотр исходной пары."""
        return preview_spare_merge(
            target_id=self.target.pk, source_ids=[self.source.pk], actor=kwargs.pop('actor', self.reviewer), **kwargs,
        )

    def apply(self, preview=None, **kwargs):
        """Подтверждает явную пару с обязательной причиной."""
        return merge_spares(
            confirmation=(preview or self.preview())['confirmation'], actor=kwargs.pop('actor', self.reviewer),
            reason=kwargs.pop('reason', 'Проверены одинаковая деталь и исходные документы'), **kwargs,
        )

    def receipt(self, spare=None, warehouse=None, price=20):
        """Создаёт исходный документ, который нельзя перепроводить при переносе ссылки."""
        return Receipt.objects.create(
            spare=spare or self.source, warehouse=warehouse or self.first,
            measure=self.measure, company=self.company, contractor=self.contractor,
            quantity=5, price=price, date=timezone.localdate(), invoice_number='merge-reference',
        )

    def test_merge_preserves_all_financial_fields_ids_and_old_reference_snapshots(self):
        """Переносит все обычные FK, сохраняя количества, счета, историю пересчёта и старый JSON."""
        receipt = self.receipt()
        WriteOff.objects.create(
            spare=self.source, warehouse=self.first, measure=self.measure, company=self.company,
            quantity=1, price=20, date=timezone.localdate(), worker=self.worker,
        )
        post_transfer(source=self.source_stock, destination=self.second, quantity=2, date=timezone.localdate(), actor=self.root)
        Movement.objects.create(spare=self.source, from_warehouse=self.first, to_warehouse=self.second)
        StockMinimum.objects.create(spare=self.source, warehouse=self.first, company=self.company, measure=self.measure, minimum=3)
        self.source_stock.refresh_from_db()
        count = record_inventory_count(
            self.source_stock, actor=self.reviewer, counted_quantity=self.source_stock.actual_balance,
        )
        old_count = type(count).objects.values().get(pk=count.pk)
        historical = StockRequest.objects.create(
            kind='receipt', title='Проведённая старая заявка', payload={'spare': self.source.pk},
            status=StockRequest.Status.APPLIED, created_by_name='old-operator',
        )
        models = (Stock, Receipt, WriteOff, StockTransfer, Movement, StockMinimum)
        before = {model: list(model.objects.order_by('pk').values()) for model in models}
        audit = self.apply()
        self.assertEqual(audit.actor_id, self.reviewer.pk)
        self.assertEqual(audit.target_id, self.target.pk)
        self.assertEqual(audit.snapshot['sources'][0]['sku'], 'OLD-77')
        for model in models:
            expected = [{**row, 'spare_id': self.target.pk} for row in before[model]]
            self.assertEqual(list(model.objects.order_by('pk').values()), expected)
        self.assertEqual(type(count).objects.values().get(pk=count.pk), old_count)
        historical.refresh_from_db()
        self.assertEqual(historical.payload, {'spare': self.source.pk})
        self.source.refresh_from_db()
        self.assertEqual((self.source.merged_into_id, self.source.sku, self.source.name),
                         (self.target.pk, 'OLD-77', 'Фильтр масла старое имя'))
        self.assertEqual(Spares.objects.active().filter(pk=self.source.pk).count(), 0)
        self.assertTrue(Receipt.objects.filter(pk=receipt.pk, spare=self.target).exists())

    def test_no_permission_and_director_extra_permission_cannot_preview_or_merge(self):
        """Оператор и директор с прежним лишним разрешением не получают право объединения."""
        preview = self.preview()
        for actor in (self.operator, self.director):
            with self.subTest(actor=actor.username), self.assertRaises(PermissionDenied):
                self.preview(actor=actor)
            with self.subTest(actor=actor.username), self.assertRaises(PermissionDenied):
                self.apply(preview, actor=actor)
        self.assertFalse(SpareMergeAudit.objects.exists())

    def test_document_cancel_after_merge_uses_the_same_stock_id(self):
        """После объединения отмена обращает прежнюю партию, не перепроводя и не создавая новый остаток."""
        receipt = self.receipt()
        self.apply()
        receipt.cancel(actor=self.root, reason='Сверка отмены после объединения')
        self.source_stock.refresh_from_db()
        self.target_stock.refresh_from_db()
        self.assertEqual(self.source_stock.spare_id, self.target.pk)
        self.assertEqual((self.source_stock.actual_balance, self.source_stock.input_quantity), (20, 0))
        self.assertEqual(self.target_stock.actual_balance, 10)
        self.assertEqual(Stock.objects.count(), 2)

    def test_scope_includes_canceled_documents_and_both_movement_warehouses(self):
        """Исторический отменённый документ и второй конец перемещения тоже требуют ответственности."""
        receipt = self.receipt(warehouse=self.second)
        receipt.cancel(actor=self.root, reason='Старая отмена')
        self.scope.warehouses.remove(self.second)
        with self.assertRaises(PermissionDenied):
            self.preview()
        Receipt.objects.filter(pk=receipt.pk).delete()
        Stock.objects.filter(warehouse=self.second).delete()
        Movement.objects.create(spare=self.source, from_warehouse=self.first, to_warehouse=self.second)
        with self.assertRaises(PermissionDenied):
            self.preview()

    def test_unused_records_can_merge_without_warehouse_assignment(self):
        """Отдельное право достаточно для двух неиспользуемых записей без скрытых складских ссылок."""
        target = Spares.objects.create(name='Пустая основная запись')
        source = Spares.objects.create(name='Пустая старая запись')
        self.scope.responsible_users.remove(self.reviewer)
        preview = preview_spare_merge(target_id=target.pk, source_ids=[source.pk], actor=self.reviewer)
        self.assertEqual(preview['warehouse_ids'], [])
        self.assertTrue(preview['can_merge'])
        merge_spares(confirmation=preview['confirmation'], actor=self.reviewer, reason='Проверен пустой дубль')
        source.refresh_from_db()
        self.assertEqual(source.merged_into_id, target.pk)

    def test_stock_key_and_minimum_collisions_are_blocked_without_summing(self):
        """Совпадающие ключи остатка и правила минимума требуют отдельной сверки."""
        self.source_stock.price = 10
        Stock.objects.filter(pk=self.source_stock.pk).update(price=10)
        preview = self.preview()
        self.assertFalse(preview['can_merge'])
        self.assertTrue(any('ключи остатков' in value for value in preview['blockers']))
        self.assertEqual(preview['confirmation'], '')
        Stock.objects.filter(pk=self.source_stock.pk).update(price=20)
        for spare in (self.target, self.source):
            StockMinimum.objects.create(spare=spare, warehouse=self.first, company=self.company, measure=self.measure, minimum=3)
        self.assertFalse(self.preview()['can_merge'])
        self.assertFalse(SpareMergeAudit.objects.exists())

    def test_different_nonempty_skus_and_units_block_merge(self):
        """Конфликт артикулов и единиц нельзя скрыть переносом справочной ссылки."""
        self.target.sku = 'NEW-99'
        self.target.save()
        self.assertTrue(any('артикулы' in value for value in self.preview()['blockers']))
        self.target.sku = None
        self.target.save()
        Stock.objects.filter(pk=self.source_stock.pk).update(measure=None)
        self.assertTrue(any('единицы измерения' in value for value in self.preview()['blockers']))

    def test_manual_category_difference_is_explicit_warning_and_strict_batch_blocks_it(self):
        """Ручная проверка явно сохраняет основную категорию, строгий пакет отказывается от конфликта."""
        self.source.category = SpareCategory.objects.get(code='engine')
        self.source.save()
        preview = self.preview()
        self.assertTrue(preview['can_merge'])
        self.assertTrue(preview['warnings'])
        self.assertEqual(preview['target']['category_name'], self.category.name)
        self.assertFalse(self.preview(strict=True)['can_merge'])
        self.apply(preview)
        self.target.refresh_from_db()
        self.assertEqual(self.target.category_id, self.category.pk)

    def test_pending_requests_of_every_kind_and_pending_inventory_sheet_block_merge(self):
        """Не переписывает неизменяемые снимки незавершённых заявок и ведомостей."""
        for kind, payload in (
            ('receipt', {'spare': self.source.pk}),
            ('receipt_invoice', {'lines': [{'spare': self.source.pk}]}),
            ('writeoff', {'spares_list': self.source_stock.pk}),
            ('transfer', {'source': self.source_stock.pk, 'destination': self.second.pk}),
        ):
            request = StockRequest.objects.create(kind=kind, title='Ожидает', payload=payload, created_by_name='old')
            with self.subTest(kind=kind):
                self.assertTrue(any('складские заявки' in value for value in self.preview()['blockers']))
            request.delete()
        submit_inventory_sheet(warehouse=self.first, actor=self.operator, entries=[(self.source_stock, 20)])
        self.assertTrue(any('инвентаризационная' in value for value in self.preview()['blockers']))

    def test_transfer_destination_is_warehouse_id_not_stock_reference(self):
        """Совпадение числового ID склада назначения со складской строкой не создаёт ложную зависимость."""
        unrelated = Spares.objects.create(name='Другая деталь для заявки')
        other_stock = Stock.objects.create(spare=unrelated, warehouse=self.first, company=self.company, price=1)
        StockRequest.objects.create(
            kind='transfer', title='Другая заявка', payload={'source': other_stock.pk, 'destination': self.source_stock.pk},
            created_by_name='old',
        )
        self.assertTrue(self.preview()['can_merge'])

    def test_preview_version_detects_balance_reference_and_scope_changes(self):
        """Между просмотром и записью заново проверяются и факты, и складские полномочия."""
        preview = self.preview()
        Stock.objects.filter(pk=self.source_stock.pk).update(actual_balance=21)
        with self.assertRaisesMessage(ValidationError, 'Данные изменились'):
            self.apply(preview)
        preview = self.preview()
        self.scope.responsible_users.remove(self.reviewer)
        with self.assertRaises(PermissionDenied):
            self.apply(preview)
        self.source.refresh_from_db()
        self.assertIsNone(self.source.merged_into_id)

    def test_tokens_are_actor_bound_expiring_and_cannot_be_replayed(self):
        """Переносит только подписанную пару этого сотрудника и не повторяет уже выполненное событие."""
        preview = self.preview()
        self.assertEqual(preview_from_confirmation(confirmation=preview['confirmation'], actor=self.reviewer)['version'], preview['version'])
        with self.assertRaises(ValidationError):
            self.apply(preview, actor=self.root)
        with patch('django.core.signing.time.time', return_value=timezone.now().timestamp() + 3600):
            with self.assertRaises(ValidationError):
                self.apply(preview)
        with self.assertRaises(ValidationError):
            merge_spares(confirmation=preview['confirmation'] + 'bad', actor=self.reviewer, reason='Неверная подпись')
        self.apply(preview)
        with self.assertRaises(ValidationError):
            self.apply(preview)
        self.assertEqual(SpareMergeAudit.objects.count(), 1)

    def test_audit_failure_rolls_back_every_reference_and_archive_flag(self):
        """Ошибка последнего шага не оставляет частично перенесённых документов или архивных источников."""
        receipt = self.receipt()
        preview = self.preview()
        with patch('spares.spare_merge_services.SpareMergeAudit.objects.create', side_effect=IntegrityError('audit failed')):
            with self.assertRaises(IntegrityError):
                self.apply(preview)
        receipt.refresh_from_db()
        self.source_stock.refresh_from_db()
        self.source.refresh_from_db()
        self.assertEqual((receipt.spare_id, self.source_stock.spare_id), (self.source.pk, self.source.pk))
        self.assertIsNone(self.source.merged_into_id)
        self.assertFalse(SpareMergeAudit.objects.exists())

    def test_repeated_merge_flattens_old_aliases_and_preserves_every_original_id(self):
        """Ранее объединённые имена указывают непосредственно на новую основную запись без цепочек."""
        first_audit = self.apply()
        new_target = Spares.objects.create(name='Новая основная запись', category=self.category)
        preview = preview_spare_merge(target_id=new_target.pk, source_ids=[self.target.pk], actor=self.reviewer)
        merge_spares(confirmation=preview['confirmation'], actor=self.reviewer, reason='Дополнительная ручная сверка')
        self.source.refresh_from_db()
        self.target.refresh_from_db()
        self.assertEqual((self.source.merged_into_id, self.target.merged_into_id), (new_target.pk, new_target.pk))
        first_audit.refresh_from_db()
        self.assertEqual(first_audit.target_id, self.target.pk)

    def test_inconsistent_old_alias_references_are_not_silently_ignored(self):
        """Старые ошибочные ссылки на архив не обходят сверку складов и проверку целостности."""
        from spares.spare_identity import archive_spares
        old_alias = Spares.objects.create(name='Импортированный старый алиас')
        Stock.objects.create(spare=old_alias, company=self.company, warehouse=self.second, price=77)
        archive_spares([old_alias.pk], self.target.pk)
        preview = self.preview()
        self.assertFalse(preview['can_merge'])
        self.assertTrue(any('архивного алиаса' in value for value in preview['blockers']))
        self.scope.warehouses.remove(self.second)
        with self.assertRaises(PermissionDenied):
            self.preview()

    def test_strict_batch_merges_only_normalized_compatible_legacy_records(self):
        """Строгий режим допускает только явно одинаковые нормализованные имена и определённую категорию."""
        source = legacy_spare(name='  ФИЛЬТР  МАСЛА ОСНОВНОЙ ', category=self.category)
        preview = preview_spare_merge(target_id=self.target.pk, source_ids=[source.pk], actor=self.reviewer, strict=True)
        self.assertTrue(preview['can_merge'])
        self.assertTrue(preview['strict'])
        merge_spares(confirmation=preview['confirmation'], actor=self.reviewer, reason='Точный нормализованный дубль')
        source.refresh_from_db()
        self.assertEqual(source.merged_into_id, self.target.pk)
        self.assertFalse(self.preview(strict=True)['can_merge'])

    def test_reason_is_required_and_archived_ids_cannot_be_used_by_stale_writes(self):
        """После объединения устаревшие формы не создают новые остатки, документы, минимумы или заявки."""
        preview = self.preview()
        with self.assertRaises(ValidationError):
            self.apply(preview, reason=' ')
        self.apply(preview)
        for action in (
            lambda: Stock.objects.create(spare=self.source, company=self.company, warehouse=self.first, price=99),
            lambda: self.receipt(price=99),
            lambda: StockMinimum.objects.create(spare=self.source, company=self.company, warehouse=self.first, minimum=2),
            lambda: submit_stock_request('receipt', {'warehouse': self.first.pk, 'spare': self.source.pk}, actor=self.operator, title='Старая форма'),
            lambda: apply_request('receipt', {'warehouse': self.first.pk, 'spare': self.source.pk}, self.reviewer),
            lambda: submit_stock_request('receipt_invoice', {'header': {'warehouse': self.first.pk}, 'lines': [{'spare': self.source.pk}]}, actor=self.operator, title='Старая накладная'),
        ):
            with self.assertRaisesMessage(ValidationError, 'уже объединена'):
                action()
        self.assertFalse(StockRequest.objects.exists())
