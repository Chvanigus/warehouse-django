"""Проверки осторожной классификации, ручного выбора и неизменности складских данных."""

from decimal import Decimal
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse

from spares.catalog_forms import SpareCatalogForm
from spares.classification import classify_name, find_name_duplicates
from spares.models import Company, SpareCategory, Spares, Stock, Warehouses
from spares.report_forms import StockFilterForm
from spares.tests.spare_fixtures import legacy_spare


class ClassificationRuleTests(SimpleTestCase):
    """Отделяет явные наименования от общих, неоднозначных и чисто цифровых."""

    def test_specific_part_types_take_precedence_over_system_mentions(self):
        """Крепёж и уплотнения не должны стать насосами по упоминанию узла назначения."""
        examples = {
            'Болт топливного насоса М10': 'fasteners', 'Прокладка ГБЦ': 'seals_bearings',
            'Подшипник генератора': 'seals_bearings', 'Фильтр топливный КАМАЗ': 'filters',
            'Ремень генератора': 'belts_hoses', 'Шланг тормозной': 'belts_hoses',
            'Насос топливный': 'fuel', 'Насос водяной': 'cooling', 'Насос ГУР': 'steering',
            'Масляный радиатор': 'lubrication', 'Колодки тормозные': 'brakes',
            'Лампа 24В': 'electrical', 'Шина 315/80 R22.5': 'wheels',
            'Гайковерт пневматический': 'tools', 'Болторез': 'tools', 'Винтовой компрессор': 'pneumatics',
            'Ремень безопасности': 'body', 'Рукав термоусадочный': 'electrical',
            'Ф/ВОЗДУШНЫЙ Р788963': 'filters', 'Ф/МАСЛЕННЫЙ 5103': 'filters',
            'РВД 19Х1250': 'belts_hoses', 'Штуцер соединительный М18': 'fittings',
            'Звездочка Z-15': 'mechanical', 'Вал 152.03.00.612': 'mechanical',
            'Лемех плуга': 'agricultural', 'Транспортер зерновой': 'agricultural',
            'Г/ЦИЛИНДР 50-100': 'hydraulics', 'НШ-32-Л': 'hydraulics',
            'Сельхозшина 13,6-38': 'wheels', 'Электроды АНО-21': 'consumables',
            'Метчик М10': 'tools', 'Набор комбинированных ключей': 'tools',
            '3804304 Сальник привода компрессора': 'seals_bearings',
            '123-45 Болт топливного насоса': 'fasteners',
        }
        for name, category in examples.items():
            with self.subTest(name=name):
                result = classify_name(name)
                self.assertEqual(result.code, category)
                self.assertTrue(result.needs_review)

    def test_ambiguous_and_unspecific_names_remain_explicitly_unknown(self):
        """Не угадывать систему для общих узлов и нескольких противоречащих признаков."""
        for name in (
            'Насос', 'Клапан', 'Крышка', '5320-100', 'Ремкомплект', 'Датчик топливный',
            'Шина медная', 'Компрессор кондиционера',
            'Накладка 123', 'Колодка соединительная',
        ):
            with self.subTest(name=name):
                result = classify_name(name)
                self.assertEqual(result.code, 'unknown')
                self.assertEqual(result.confidence, 0)
                self.assertTrue(result.needs_review)

    def test_duplicate_normalization_keeps_dimension_and_article_symbols(self):
        """Нормализовать регистр и пробелы, сохраняя различия размеров и артикула."""
        report = find_name_duplicates([
            {'id': 1, 'name': '  Колесо  10/20', 'sku': 'A'},
            {'id': 2, 'name': 'колесо 10/20', 'sku': 'B'},
            {'id': 3, 'name': 'Колесо 10-20', 'sku': 'C'},
        ])
        self.assertEqual(report['exact_name'], [])
        self.assertEqual(len(report['normalized_name']), 1)
        self.assertEqual([item['id'] for item in report['normalized_name'][0]['items']], [1, 2])


class CategoryWorkflowTests(TestCase):
    """Защищает ручные категории и складские данные при автоматическом назначении."""

    def setUp(self):
        """Подготовить системные категории миграции и одну складскую позицию."""
        self.fuel = SpareCategory.objects.get(code='fuel')
        self.unknown = SpareCategory.objects.get(code='unknown')
        self.spare = Spares.objects.create(name='Насос топливный', sku='F-10')
        self.stock = Stock.objects.create(
            spare=self.spare, warehouse=Warehouses.objects.create(name='Склад'),
            company=Company.objects.create(name='Фирма'), actual_balance=Decimal('12.50'),
            input_quantity=Decimal('17.00'), output_quantity=Decimal('4.50'),
        )

    def test_dry_run_is_read_only_and_apply_is_idempotent(self):
        """Две записи дают тот же результат, а обычный запуск ничего не сохраняет."""
        before = list(Stock.objects.values())
        unknown = Spares.objects.create(name='Насос')
        call_command('classify_spares', stdout=StringIO())
        self.spare.refresh_from_db()
        self.assertIsNone(self.spare.category_id)
        call_command('classify_spares', apply=True, stdout=StringIO())
        self.spare.refresh_from_db()
        unknown.refresh_from_db()
        self.assertEqual(self.spare.category_id, self.fuel.pk)
        self.assertEqual(self.spare.category_source, 'auto')
        self.assertTrue(self.spare.category_needs_review)
        self.assertEqual(unknown.category_id, self.unknown.pk)
        output = StringIO()
        call_command('classify_spares', apply=True, stdout=output)
        self.assertIn('Изменений: 0.', output.getvalue())
        self.assertEqual(list(Stock.objects.values()), before)
        self.assertEqual(self.spare.sku, 'F-10')

    def test_manual_assignments_and_unmarked_existing_categories_are_preserved(self):
        """Не переопределять ни ручное «не определено», ни категорию стороннего справочника."""
        records = [
            legacy_spare(name='Насос топливный', category=self.unknown, category_source='manual'),
            legacy_spare(name='Насос топливный', category=self.fuel),
            legacy_spare(name='Насос топливный', category_source='manual'),
        ]
        before = list(Spares.objects.filter(pk__in=[item.pk for item in records]).values())
        call_command('classify_spares', apply=True, stdout=StringIO())
        self.assertEqual(list(Spares.objects.filter(pk__in=[item.pk for item in records]).values()), before)

    def test_manual_form_marks_confirmed_category_and_preserves_it_on_rename(self):
        """Сохранять подтверждение отдельно от служебной уверенности автоматики."""
        form = SpareCatalogForm(
            {'name': self.spare.name, 'sku': self.spare.sku, 'category': self.fuel.pk, 'confirm_category': 'on'},
            instance=self.spare,
        )
        self.assertTrue(form.is_valid(), form.errors)
        spare = form.save()
        self.assertEqual(spare.category_source, 'manual')
        self.assertFalse(spare.category_needs_review)
        self.assertIsNone(spare.category_confidence)
        rename = SpareCatalogForm(
            {'name': 'Насос топливный новый', 'sku': spare.sku, 'category': self.fuel.pk}, instance=spare,
        )
        self.assertTrue(rename.is_valid(), rename.errors)
        spare = rename.save()
        self.assertEqual(spare.category_source, 'manual')
        self.assertFalse(spare.category_needs_review)

    def test_catalog_filter_and_manual_edit_permissions(self):
        """Показывать категорию и неопределённые позиции в доступном справочнике."""
        user = get_user_model().objects.create_superuser('categories-admin', password='pass')
        self.client.force_login(user)
        known = Spares.objects.create(name='Форсунка', category=self.fuel)
        response = self.client.get(reverse('catalog:list', args=['spares']), {'category': self.fuel.pk})
        self.assertEqual([row[0] for row in response.context['rows']], [known.pk])
        unknown = self.client.get(reverse('catalog:list', args=['spares']), {'category': 'unknown'})
        self.assertEqual([row[0] for row in unknown.context['rows']], [self.spare.pk])
        self.assertContains(unknown, 'Не определено')
        self.assertContains(self.client.get(reverse('catalog:list', args=['categories'])), 'Топливная система')

    def test_stock_category_filter_includes_null_for_unknown(self):
        """Неопределённая категория включает новые записи без ссылки на справочник."""
        filters = StockFilterForm({'category': self.unknown.pk, 'needs_review': 'on'})
        self.assertTrue(filters.is_valid(), filters.errors)
        self.assertEqual(list(filters.filter_groups(Stock.objects.all())), [self.stock])
        filters = StockFilterForm({'category': self.fuel.pk})
        self.assertFalse(filters.filter_groups(Stock.objects.all()).exists())

    def test_duplicate_report_never_merges_or_changes_quantity(self):
        """Одинаковое имя и полный ключ лишь попадают в отчёт для ручной сверки."""
        duplicate = legacy_spare(name=self.spare.name, sku='OTHER')
        other = Stock(
            spare=self.spare, warehouse=self.stock.warehouse, company=self.stock.company,
            actual_balance=3,
        )
        # Исторические дубли могли появиться до проверки ключа в Stock.save().
        Stock.objects.bulk_create([other])
        before = list(Stock.objects.values())
        with TemporaryDirectory() as directory:
            destination = Path(directory) / 'duplicates.json'
            call_command('analyze_spare_duplicates', report=destination, stdout=StringIO())
            report = json.loads(destination.read_text(encoding='utf-8'))
        self.assertEqual(len(report['exact_name']), 1)
        self.assertEqual({item['id'] for item in report['exact_name'][0]['items']}, {self.spare.pk, duplicate.pk})
        self.assertEqual({item['id'] for item in report['stock_keys'][0]['items']}, {self.stock.pk, other.pk})
        self.assertEqual(list(Stock.objects.values()), before)

    def test_export_analysis_is_read_only_and_cannot_be_applied(self):
        """Экспорт можно анализировать без SQL и нельзя использовать как команду записи."""
        with TemporaryDirectory() as directory:
            source, destination = Path(directory) / 'spares.json', Path(directory) / 'categories.json'
            source.write_text(json.dumps([{'id': 100, 'name': 'Насос топливный', 'sku': None}]), encoding='utf-8')
            with self.assertNumQueries(0):
                call_command('classify_spares', input=source, report=destination, stdout=StringIO())
            self.assertEqual(json.loads(destination.read_text(encoding='utf-8'))['counts'], {'fuel': 1})
            with self.assertRaises(CommandError):
                call_command('classify_spares', input=source, apply=True, stdout=StringIO())


class CategoryMigrationTests(TransactionTestCase):
    """Проверяет обновление существующей базы с номенклатурой, документами и остатками."""

    def test_upgrade_marks_existing_spares_unknown_and_preserves_warehouse_rows(self):
        """Миграция меняет только новые поля, сохраняя ID, артикулы и все количества."""
        executor = MigrationExecutor(connection)
        leaves = executor.loader.graph.leaf_nodes()
        old_target = [('spares', '0043_active_operation_date_indexes')]
        try:
            executor.migrate(old_target)
            old = executor.loader.project_state(old_target).apps
            spare = old.get_model('spares', 'Spares').objects.create(name='Старая деталь', sku='OLD-1')
            warehouse = old.get_model('spares', 'Warehouses').objects.create(name='Склад миграции')
            company = old.get_model('spares', 'Company').objects.create(name='Фирма миграции')
            contractor = old.get_model('spares', 'Contractors').objects.create(
                name='Поставщик', contact='', contact_name='',
            )
            old.get_model('spares', 'Stock').objects.create(
                spare_id=spare.pk, warehouse_id=warehouse.pk, company_id=company.pk,
                actual_balance='4.25', input_quantity='7.50', output_quantity='3.25',
            )
            old.get_model('spares', 'Receipt').objects.create(
                spare_id=spare.pk, warehouse_id=warehouse.pk, company_id=company.pk,
                contractor_id=contractor.pk, price='10.00', quantity='7.50', amount='75.00',
                invoice_number='OLD-INVOICE', date='2026-01-02',
            )
            stocks_before = list(old.get_model('spares', 'Stock').objects.values())
            receipts_before = list(old.get_model('spares', 'Receipt').objects.values())
            executor = MigrationExecutor(connection)
            executor.migrate([('spares', '0044_spare_categories')])
            new = executor.loader.project_state([('spares', '0044_spare_categories')]).apps
            upgraded = new.get_model('spares', 'Spares').objects.get(pk=spare.pk)
            self.assertEqual((upgraded.name, upgraded.sku), ('Старая деталь', 'OLD-1'))
            self.assertEqual(upgraded.category.code, 'unknown')
            self.assertTrue(upgraded.category_needs_review)
            self.assertEqual(list(new.get_model('spares', 'Stock').objects.values()), stocks_before)
            self.assertEqual(list(new.get_model('spares', 'Receipt').objects.values()), receipts_before)
        finally:
            MigrationExecutor(connection).migrate(leaves)
