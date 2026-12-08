"""Проверка страницы качества данных, границ доступа и ограниченной выдачи дублей."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from spares.models import Company, SpareCategory, Spares, Stock, Warehouses
from spares.tests.scopes import assign_warehouses
from spares.tests.spare_fixtures import create_legacy_spares, legacy_spare


class DataQualityTests(TestCase):
    """Проверяет общий справочник имён отдельно от остатков доступных складов."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт точные и нормализованные совпадения, неизвестные категории и закрытые остатки."""
        cls.viewer = get_user_model().objects.create_user('quality-viewer')
        cls.stock_reader = get_user_model().objects.create_user('quality-stock-only')
        cls.catalog_reader = get_user_model().objects.create_user('quality-catalog-only')
        permissions = Permission.objects.filter(content_type__app_label='spares')
        cls.viewer.user_permissions.add(*permissions.filter(codename__in=('view_spares', 'view_stock')))
        cls.stock_reader.user_permissions.add(permissions.get(codename='view_stock'))
        cls.catalog_reader.user_permissions.add(permissions.get(codename='view_spares'))
        cls.warehouse = Warehouses.objects.create(name='Склад качества')
        cls.hidden = Warehouses.objects.create(name='Закрытый склад качества')
        assign_warehouses(cls.viewer, cls.warehouse)
        assign_warehouses(cls.stock_reader, cls.warehouse)
        company = Company.objects.create(name='Фирма качества')
        cls.first = Spares.objects.create(name='Деталь качества', sku='QUALITY-1')
        legacy_spare(name='Деталь качества', sku='QUALITY-2')
        legacy_spare(name='  ДЕТАЛЬ   КАЧЕСТВА  ', sku='QUALITY-3')
        unknown = SpareCategory.objects.get(code='unknown')
        Spares.objects.create(name='Неизвестная категория', category=unknown, category_needs_review=False)
        known = SpareCategory.objects.create(name='Категория качества', code='quality-test')
        hidden_part = Spares.objects.create(name='Закрытая складская деталь', category=known, category_needs_review=False)
        Stock.objects.bulk_create([
            Stock(spare=cls.first, warehouse=cls.warehouse, company=company, price=5, actual_balance=-2),
            Stock(spare=cls.first, warehouse=cls.warehouse, company=company, price=5, actual_balance=8),
            Stock(spare=hidden_part, warehouse=cls.hidden, company=company, price=9, actual_balance=-88),
            Stock(spare=hidden_part, warehouse=cls.hidden, company=company, price=9, actual_balance=20),
        ])

    def setUp(self):
        """Входит с просмотром справочника и одной складской областью."""
        self.client.force_login(self.viewer)
        self.url = reverse('spares:data_quality')

    def test_name_analysis_reuses_exact_and_normalized_grouping(self):
        """Разделяет точные имена и кандидатов после нормализации без объединения записей."""
        response = self.client.get(self.url)
        self.assertEqual(response.context['exact_count'], 1)
        self.assertEqual(response.context['normalized_count'], 1)
        self.assertEqual(response.context['duplicate_groups'][0]['count'], 2)
        normalized = self.client.get(self.url, {'kind': 'normalized_name'})
        self.assertEqual(normalized.context['duplicate_groups'][0]['count'], 3)
        self.assertContains(normalized, 'Числа и знаки сохраняются')

    def test_unknown_and_review_counts_link_to_matching_catalog_filters(self):
        """Считает пустую ссылку и системную неизвестную категорию одинаково с каталогом."""
        response = self.client.get(self.url)
        self.assertEqual(response.context['category_counts'], {'unknown': 4, 'review': 3})
        unknown_url = reverse('catalog:list', args=['spares']) + '?category=unknown'
        review_url = reverse('catalog:list', args=['spares']) + '?needs_review=1'
        self.assertContains(response, unknown_url)
        self.assertContains(response, review_url)
        self.assertEqual(self.client.get(unknown_url).context['paginator'].count, 4)
        self.assertEqual(self.client.get(review_url).context['paginator'].count, 3)

    def test_stock_duplicates_and_negative_balances_follow_warehouse_scope(self):
        """Не раскрывает отрицательное количество, цены и дубли закрытого склада."""
        response = self.client.get(self.url, {'kind': 'stock'})
        self.assertEqual(response.context['stock_duplicate_count'], 1)
        self.assertEqual(response.context['negative_balance_count'], 1)
        self.assertEqual(response.context['duplicate_groups'][0]['count'], 2)
        self.assertContains(response, 'Склад качества')
        self.assertNotContains(response, 'Закрытый склад качества')
        self.assertNotContains(response, 'Закрытая складская деталь')
        self.assertNotContains(response, '-88')

    def test_separate_model_permissions_and_read_only_methods(self):
        """Проверяет вход, разные права просмотра и отсутствие операций записи на странице."""
        before = (Spares.objects.count(), list(Stock.objects.order_by('pk').values_list('actual_balance', flat=True)))
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.client.force_login(self.catalog_reader)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.get(self.url, {'kind': 'stock'}).status_code, 403)
        self.client.force_login(self.stock_reader)
        stock = self.client.get(self.url)
        self.assertEqual(stock.context['kind'], 'stock')
        self.assertNotContains(stock, 'category=unknown')
        self.assertEqual(self.client.get(self.url, {'kind': 'exact_name'}).status_code, 403)
        self.client.force_login(get_user_model().objects.create_user('quality-unprivileged'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(before, (Spares.objects.count(), list(Stock.objects.order_by('pk').values_list('actual_balance', flat=True))))

    def test_groups_are_paginated_and_each_preview_is_bounded(self):
        """Ограничивает HTML 25 группами и десятью записями даже для очень большого совпадения."""
        create_legacy_spares([{'name': f'Группа {index:02d}'} for index in range(35) for _ in range(2)])
        create_legacy_spares([{'name': 'Большая группа'} for _ in range(30)])
        first = self.client.get(self.url, {'page_size': 100})
        self.assertEqual(len(first.context['duplicate_groups']), 25)
        self.assertEqual(first.context['paginator'].per_page, 25)
        large = next(group for group in first.context['duplicate_groups'] if group['name'] == 'Большая группа')
        self.assertEqual(large['count'], 30)
        self.assertEqual(len(large['preview']), 10)
        second = self.client.get(self.url, {'page': 2})
        self.assertEqual(len(second.context['duplicate_groups']), 12)
        self.assertFalse({group['name'] for group in first.context['duplicate_groups']}
                         & {group['name'] for group in second.context['duplicate_groups']})
