"""Проверки ограниченного HTML и поиска больших инвентаризационных ведомостей."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from spares.models import Company, Spares, Stock, WarehouseGroup, Warehouses


class InventorySheetPerformanceTests(TestCase):
    """Поддерживает выбор тысяч позиций без тысяч вариантов в каждой строке формы."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт большой разрешённый склад и отдельную недоступную позицию."""
        cls.user = get_user_model().objects.create_user('inventory-search-counter')
        cls.user.user_permissions.add(Permission.objects.get(content_type__app_label='spares', codename='add_inventorysheet'))
        cls.warehouse = Warehouses.objects.create(name='Доступный склад')
        cls.other = Warehouses.objects.create(name='Чужой склад')
        company = Company.objects.create(name='Фирма')
        parts = Spares.objects.bulk_create([Spares(name=f'Позиция {index:04}') for index in range(1000)])
        Stock.objects.bulk_create([Stock(spare=part, company=company, warehouse=cls.warehouse) for part in parts])
        Stock.objects.create(spare=parts[0], company=company, warehouse=cls.other, actual_balance=3)
        group = WarehouseGroup.objects.create(name='Ответственные')
        group.warehouses.add(cls.warehouse)
        group.responsible_users.add(cls.user)

    def test_sheet_keeps_selected_only_options_for_thousand_positions(self):
        """Форма содержит короткие варианты выбора и сохраняет защиту снимка остатков."""
        self.client.force_login(self.user)
        response = self.client.get(reverse('inventory_sheets:add'), {'warehouse': self.warehouse.pk})
        self.assertEqual(response.status_code, 200)
        self.assertLess(len(response.content), 150000)
        first = response.context['lines'].forms[0]
        self.assertIn('warehouse=', str(first.fields['stock'].widget.attrs['data-lookup-url']))
        self.assertLess(str(first['stock']).count('<option'), 3)
        self.assertEqual(first.fields['stock'].queryset.count(), 1000)

    def test_inventory_lookup_includes_zero_but_excludes_other_warehouses(self):
        """Пересчёт ищет нулевые позиции только в разрешённой области и одной странице."""
        self.client.force_login(self.user)
        url = reverse('lookups:inventory_stock')
        data = self.client.get(url, {'warehouse': self.warehouse.pk}).json()
        self.assertEqual(len(data['results']), 25)
        self.assertTrue(data['more'])
        self.assertTrue(all(row['balance'] == '0.00' for row in data['results']))
        self.assertEqual(self.client.get(url, {'warehouse': self.other.pk}).json()['results'], [])
