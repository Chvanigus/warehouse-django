"""Проверки нормализованных имён, исторических коллизий и защиты пакетной записи."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse

from spares.catalog_forms import SpareCatalogForm
from spares.models import Spares
from spares.name_normalization import normalize_spare_name, spare_name_key
from spares.spare_identity import archive_spares
from spares.tests.spare_fixtures import create_legacy_spares, legacy_spare


class SpareNameNormalizationTests(SimpleTestCase):
    """Разделяет безопасное сравнение имени и технически значимые различия."""

    def test_normalization_unifies_unicode_case_whitespace_and_yo(self):
        """Единый ключ учитывает неразрывные пробелы, регистр, лигатуры и ё/е."""
        self.assertEqual(normalize_spare_name('  ФИЛЬТР\u00a0\tЁ 10/20  '), 'фильтр е 10/20')
        self.assertEqual(spare_name_key('Фильтр Ё 10/20'), spare_name_key('фильтр е 10/20'))
        self.assertEqual(spare_name_key('Фильтр ﬁ'), spare_name_key('Фильтр fi'))

    def test_dimensions_punctuation_and_lookalike_alphabets_remain_distinct(self):
        """Не приравнивать другой размер, знак артикула или похожую букву иного алфавита."""
        names = ('Болт 10/20', 'Болт 10-20', 'Болт 10/21', 'Кольцо C', 'Кольцо С')
        self.assertEqual(len({spare_name_key(name) for name in names}), len(names))


class SpareNameGuardTests(TestCase):
    """Защищает создание, формы и массовые операции, оставляя прежние строки доступными."""

    def test_duplicate_is_rejected_independently_of_sku(self):
        """Другой артикул не разрешает создание того же нормализованного названия."""
        original = Spares.objects.create(name='Фильтр Ё 10/20', sku='A-1')
        with self.assertRaises(ValidationError):
            Spares.objects.create(name='  ФИЛЬТР е  10/20 ', sku='A-2')
        original.refresh_from_db()
        self.assertEqual((original.name, original.sku), ('Фильтр Ё 10/20', 'A-1'))
        self.assertEqual(Spares.objects.count(), 1)
        self.assertEqual(original.name_guard, original.name_key)

    def test_form_reports_name_error_and_same_record_can_be_edited(self):
        """Отображать совпадение у поля имени и разрешать редактирование той же записи."""
        original = Spares.objects.create(name='Шайба 10', sku='W-1')
        duplicate = SpareCatalogForm({'name': ' шайба 10 ', 'sku': 'W-2'})
        self.assertFalse(duplicate.is_valid())
        self.assertIn('name', duplicate.errors)
        edit = SpareCatalogForm({'name': 'ШАЙБА 10', 'sku': 'W-1'}, instance=original)
        self.assertTrue(edit.is_valid(), edit.errors)
        edit.save()
        original.refresh_from_db()
        self.assertEqual(original.name, 'ШАЙБА 10')

    def test_catalog_and_admin_show_duplicate_name_errors_without_creating_rows(self):
        """Обе формы сообщают о совпадении у имени вместо внутренней ошибки сервера."""
        Spares.objects.create(name='Крепёж HTTP', sku='HTTP-1')
        administrator = get_user_model().objects.create_superuser('name-admin', password='test-pass')
        self.client.force_login(administrator)
        for route in ('catalog:add', 'admin:spares_spares_add'):
            with self.subTest(route=route):
                url = reverse(route, args=['spares']) if route == 'catalog:add' else reverse(route)
                response = self.client.post(url, {'name': ' крепёж http ', 'sku': 'HTTP-2', '_save': '1'})
                self.assertEqual(response.status_code, 200)
                form = response.context['form'] if route == 'catalog:add' else response.context['adminform'].form
                self.assertIn('name', form.errors)
        self.assertEqual(Spares.objects.count(), 1)

    def test_catalog_handles_name_conflict_detected_at_save_as_form_error(self):
        """Повторная проверка в save не превращает гонку после проверки формы в ответ 500."""
        administrator = get_user_model().objects.create_superuser('race-admin', password='test-pass')
        self.client.force_login(administrator)
        with patch.object(SpareCatalogForm, 'save', side_effect=ValidationError({'name': 'Имя занято после проверки.'})):
            response = self.client.post(reverse('catalog:add', args=['spares']), {'name': 'Крепёж гонки', 'sku': 'RACE'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('Имя занято после проверки.', response.context['form'].errors['name'])
        self.assertFalse(Spares.objects.exists())

    def test_long_unicode_normalization_still_has_bounded_database_key(self):
        """Расширение символа при NFKC не переполняет индекс имени в PostgreSQL."""
        spare = Spares.objects.create(name='\ufdfa' * 255)
        self.assertEqual(len(spare.name_key), 64)
        self.assertGreater(len(normalize_spare_name(spare.name)), 255)

    def test_legacy_rows_are_editable_and_guard_moves_after_rename_or_delete(self):
        """Не терять защиту, когда первый держатель старой группы переименован или удалён."""
        first, second, third = create_legacy_spares([
            {'name': 'Кольцо старое', 'sku': 'L-1'},
            {'name': 'КОЛЬЦО СТАРОЕ', 'sku': 'L-2'},
            {'name': 'кольцо  старое', 'sku': 'L-3'},
        ])
        second.category_needs_review = False
        second.save(update_fields=['category_needs_review'])
        first.name = 'Кольцо новое'
        first.save(update_fields=['name'])
        second.refresh_from_db()
        self.assertFalse(second.legacy_name_collision)
        self.assertEqual(second.name_guard, spare_name_key('Кольцо старое'))
        second.delete()
        third.refresh_from_db()
        self.assertEqual(third.name_guard, third.name_key)
        self.assertFalse(third.legacy_name_collision)
        with self.assertRaises(ValidationError):
            Spares.objects.create(name='Кольцо старое')

    def test_bulk_create_is_atomic_and_metadata_bulk_update_remains_supported(self):
        """Пакетная загрузка работает для разных имён и целиком отклоняет новые коллизии."""
        rows = Spares.objects.bulk_create([Spares(name=f'Позиция {index}') for index in range(100)])
        self.assertEqual(len(rows), 100)
        self.assertTrue(all(row.name_guard == row.name_key for row in rows))
        with self.assertRaises(ValidationError):
            Spares.objects.bulk_create([Spares(name='Новая'), Spares(name=' новая ')])
        self.assertFalse(Spares.objects.filter(name='Новая').exists())
        with self.assertRaises(ValidationError):
            Spares.objects.bulk_create([Spares(name='Ещё новая'), Spares(name='ПОЗИЦИЯ 0')])
        self.assertFalse(Spares.objects.filter(name='Ещё новая').exists())
        for row in rows:
            row.category_needs_review = False
        Spares.objects.bulk_update(rows, ['category_needs_review'])
        self.assertFalse(Spares.objects.filter(category_needs_review=True).exists())

    def test_bulk_identity_updates_and_conflict_suppression_cannot_bypass_guards(self):
        """Нельзя обойти пересчёт ключа через update, bulk_update или подавление конфликтов."""
        spare = Spares.objects.create(name='Ось 10')
        for operation in (
            lambda: Spares.objects.filter(pk=spare.pk).update(name='Ось 20'),
            lambda: Spares.objects.bulk_update([spare], ['name']),
            lambda: Spares.objects.bulk_create([Spares(name='Ось 20')], ignore_conflicts=True),
            lambda: Spares.objects.filter(pk=spare.pk).update(merged_into_id=spare.pk),
        ):
            with self.assertRaises(ValidationError):
                operation()

    def test_database_rejects_missing_guard_and_duplicate_guard_even_without_model_save(self):
        """Уникальность и согласованность состояния проверяются также самой базой."""
        original = Spares.objects.create(name='Манжета 10')
        raw = models.QuerySet(model=Spares, using='default')
        for other in (
            Spares(name='Манжета 10', name_key=original.name_key, name_guard=original.name_key),
            Spares(name='Любая', name_key=spare_name_key('Любая'), name_guard=None),
        ):
            with self.assertRaises(IntegrityError), transaction.atomic():
                raw.bulk_create([other])
        self.assertEqual(Spares.objects.count(), 1)

    def test_archive_preserves_identity_and_flattens_existing_aliases(self):
        """Архивирование оставляет все ID и артикулы, а прежние алиасы ведут прямо к цели."""
        target = Spares.objects.create(name='Основная', sku='MAIN')
        source = Spares.objects.create(name='Старая', sku='OLD')
        older = Spares.objects.create(name='Ещё старая', sku='OLDER')
        stale = Spares.objects.get(pk=source.pk)
        archive_spares([older.pk], source.pk)
        archive_spares([source.pk], target.pk)
        source.refresh_from_db()
        older.refresh_from_db()
        self.assertEqual((source.pk, source.name, source.sku), (source.pk, 'Старая', 'OLD'))
        self.assertEqual((source.merged_into_id, older.merged_into_id), (target.pk, target.pk))
        self.assertEqual(list(Spares.objects.active()), [target])
        self.assertEqual(Spares.objects.count(), 3)
        with self.assertRaises(models.ProtectedError):
            stale.delete()
        with self.assertRaises(models.ProtectedError):
            Spares.objects.filter(pk=source.pk).delete()
        source.name = 'Подмена'
        with self.assertRaises(ValidationError):
            source.save()

    def test_merge_guard_refresh_protects_remaining_legacy_collision(self):
        """Объединение держателя не открывает возможность создать новый дубль оставшейся строки."""
        source = Spares.objects.create(name='Старый узел', sku='OLD-1')
        remaining = legacy_spare(name='СТАРЫЙ УЗЕЛ', sku='OLD-2')
        target = Spares.objects.create(name='Главный узел', sku='MAIN-1')
        archive_spares([source.pk], target.pk)
        remaining.refresh_from_db()
        self.assertEqual(remaining.name_guard, remaining.name_key)
        with self.assertRaises(ValidationError):
            Spares.objects.create(name=' старый узел ')

    def test_archived_fuzzy_alias_name_cannot_be_recreated_or_taken_by_another_record(self):
        """После нечёткого объединения прежнее имя ведёт к цели и не создаёт новый дубль."""
        target = Spares.objects.create(name='Фильтр топливный главный', sku='MAIN-ALIAS')
        source = Spares.objects.create(name='Фильтр топл. старый', sku='OLD-ALIAS')
        other = Spares.objects.create(name='Отдельная запчасть', sku='OTHER-ALIAS')
        archive_spares([source.pk], target.pk)
        alias_name = '  ФИЛЬТР ТОПЛ. старый  '
        with self.assertRaises(ValidationError):
            Spares.objects.create(name=alias_name, sku='RECREATED')
        with self.assertRaises(ValidationError):
            Spares.objects.bulk_create([Spares(name='Новая уникальная'), Spares(name=alias_name)])
        self.assertFalse(Spares.objects.filter(name='Новая уникальная').exists())
        other.name = alias_name
        with self.assertRaises(ValidationError):
            other.save(update_fields=['name'])
        form = SpareCatalogForm({'name': alias_name, 'sku': 'FORM-ALIAS'})
        self.assertFalse(form.is_valid())
        self.assertIn('name', form.errors)
        self.assertEqual(Spares.objects.active().count(), 2)

    def test_canonical_may_take_its_own_alias_name_when_no_active_collision_exists(self):
        """Основная запись может принять собственное историческое имя без нового участника."""
        target = Spares.objects.create(name='Узел основной', sku='MAIN-RENAME')
        source = Spares.objects.create(name='Узел прежний', sku='OLD-RENAME')
        archive_spares([source.pk], target.pk)
        form = SpareCatalogForm({'name': 'УЗЕЛ ПРЕЖНИЙ', 'sku': target.sku}, instance=target)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        target.refresh_from_db()
        self.assertEqual(target.name_key, source.name_key)
        self.assertEqual(target.name_guard, source.name_key)
        self.assertEqual(Spares.objects.active().count(), 1)


class SpareNameMigrationTests(TransactionTestCase):
    """Проверяет обновление базы с конфликтующими именами и связанными остатками."""

    def test_migration_preserves_every_old_identity_document_and_balance(self):
        """Не исправлять старые названия, суммы и количества при добавлении защиты новых имён."""
        executor = MigrationExecutor(connection)
        leaves = executor.loader.graph.leaf_nodes()
        old_target = [('spares', '0046_request_warehouse_scopes')]
        try:
            executor.migrate(old_target)
            old = executor.loader.project_state(old_target).apps
            spare_model = old.get_model('spares', 'Spares')
            first = spare_model.objects.create(name='Фильтр Ё', sku='OLD-A')
            second = spare_model.objects.create(name='  ФИЛЬТР е ', sku='OLD-B')
            warehouse = old.get_model('spares', 'Warehouses').objects.create(name='Склад миграции')
            company = old.get_model('spares', 'Company').objects.create(name='Фирма миграции')
            contractor = old.get_model('spares', 'Contractors').objects.create(name='Поставщик миграции')
            old.get_model('spares', 'Stock').objects.create(
                spare_id=second.pk, warehouse_id=warehouse.pk, company_id=company.pk,
                actual_balance='4.25', input_quantity='7.50', output_quantity='3.25', price='12.75',
            )
            old.get_model('spares', 'Receipt').objects.create(
                spare_id=first.pk, warehouse_id=warehouse.pk, company_id=company.pk,
                contractor_id=contractor.pk, price='10.00', quantity='7.50', amount='75.00',
                invoice_number='OLD-NORMALIZATION', date='2026-01-02',
            )
            before_spares = list(spare_model.objects.order_by('pk').values('id', 'name', 'sku'))
            stock_before = list(old.get_model('spares', 'Stock').objects.values())
            receipt_before = list(old.get_model('spares', 'Receipt').objects.values())
            executor = MigrationExecutor(connection)
            executor.migrate([('spares', '0047_spare_name_guards')])
            new = executor.loader.project_state([('spares', '0047_spare_name_guards')]).apps
            new_spares = new.get_model('spares', 'Spares')
            self.assertEqual(list(new_spares.objects.order_by('pk').values('id', 'name', 'sku')), before_spares)
            self.assertEqual(list(new.get_model('spares', 'Stock').objects.values()), stock_before)
            self.assertEqual(list(new.get_model('spares', 'Receipt').objects.values()), receipt_before)
            rows = list(new_spares.objects.order_by('pk'))
            self.assertEqual(rows[0].name_key, rows[1].name_key)
            self.assertEqual(rows[0].name_guard, rows[0].name_key)
            self.assertIsNone(rows[1].name_guard)
            self.assertTrue(rows[1].legacy_name_collision)
        finally:
            MigrationExecutor(connection).migrate(leaves)


@skipUnless(connection.vendor == 'postgresql', 'Конкурентная запись проверяется на PostgreSQL.')
class ConcurrentSpareNameTests(TransactionTestCase):
    """Проверяет сериализацию двух одновременных ручных добавлений одного имени."""

    def test_concurrent_normalized_creates_allow_only_one_record(self):
        """Одна вставка проходит, вторая получает проверяемую ошибку без дублирующей строки."""
        barrier = Barrier(2)

        def create(name, sku):
            """Открыть отдельное соединение и одновременно попытаться добавить запчасть."""
            try:
                barrier.wait(timeout=10)
                Spares.objects.create(name=name, sku=sku)
                return 'created'
            except ValidationError:
                return 'duplicate'
            finally:
                connections['default'].close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(create, name, sku) for name, sku in (
                ('Палец Ё 10', 'THREAD-A'), ('  ПАЛЕЦ е 10 ', 'THREAD-B'),
            )]
            self.assertEqual(sorted(future.result(timeout=15) for future in futures), ['created', 'duplicate'])
        self.assertEqual(Spares.objects.count(), 1)
