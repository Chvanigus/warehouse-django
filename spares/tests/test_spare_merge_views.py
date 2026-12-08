"""Проверки явного выбора, подписанного подтверждения и прав интерфейса объединения."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase
from django.urls import reverse

from spares.merge_models import SpareMergeAudit
from spares.models import Company, MeasureMeasurement, SpareCategory, Spares, Stock, Warehouses
from spares.tests.scopes import assign_warehouses
from spares.warehouse_roles import WAREHOUSE_ROLES


class SpareMergeViewTests(TestCase):
    """Проверяет весь ручной путь с обычным проверяющим в ограниченной складской области."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт две совместимые позиции с разными ценами и пользователей трёх ролей."""
        cls.reviewer = get_user_model().objects.create_user('merge-ui-reviewer')
        cls.operator = get_user_model().objects.create_user('merge-ui-operator')
        cls.director = get_user_model().objects.create_user('merge-ui-director')
        permissions = Permission.objects.filter(content_type__app_label='spares')
        cls.reviewer.user_permissions.add(*permissions.filter(codename__in=('view_spares', 'view_stock', 'merge_spares')))
        cls.operator.user_permissions.add(*permissions.filter(codename__in=('view_spares', 'view_stock')))
        cls.director.user_permissions.add(*permissions.filter(codename__in=('view_spares', 'view_stock', 'merge_spares')))
        director_group, _ = Group.objects.get_or_create(name=WAREHOUSE_ROLES['director'])
        cls.director.groups.add(director_group)
        cls.warehouse = Warehouses.objects.create(name='Склад ручного объединения')
        assign_warehouses(cls.reviewer, cls.warehouse)
        assign_warehouses(cls.operator, cls.warehouse)
        cls.category = SpareCategory.objects.create(name='Категория объединения', code='merge-ui-category')
        cls.target = Spares.objects.create(name='Основная деталь объединения', category=cls.category)
        cls.source = Spares.objects.create(name='Деталь для ручной сверки', category=cls.category)
        company = Company.objects.create(name='Фирма ручного объединения')
        measure = MeasureMeasurement.objects.create(name='шт. объединения')
        cls.target_stock = Stock.objects.create(spare=cls.target, warehouse=cls.warehouse, company=company,
                                               measure=measure, price=1, actual_balance=3)
        cls.source_stock = Stock.objects.create(spare=cls.source, warehouse=cls.warehouse, company=company,
                                               measure=measure, price=2, actual_balance=4)

    def setUp(self):
        """Входит как проверяющий и сохраняет адреса двух этапов."""
        self.client.force_login(self.reviewer)
        self.url = reverse('spares:spare_merge')
        self.confirm_url = reverse('spares:spare_merge_confirm')

    def preview(self):
        """Открывает проверку совместимых записей и возвращает подписанное подтверждение."""
        response = self.client.post(self.url, {'target': self.target.pk, 'sources': [self.source.pk]})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['preview']['can_merge'])
        return response, response.context['form']['confirmation'].value()

    def test_selection_and_preview_preserve_data_and_expose_consequences(self):
        """Показывает ID, категории, связи и склады, не применяя объединение при просмотре."""
        selection = self.client.get(self.url, {'target': self.target.pk, 'sources': [self.source.pk]})
        sources = str(selection.context['form']['sources'])
        self.assertIn('multiple', sources)
        self.assertEqual(sources.count('<option'), 2)
        self.assertContains(selection, 'warehouse-choice.js')
        response, confirmation = self.preview()
        self.assertTrue(confirmation)
        for text in (self.target.name, self.source.name, self.category.name, self.warehouse.name,
                     'Затронутые связи', 'Основная запчасть — сохранится', 'Причина объединения'):
            self.assertContains(response, text)
        self.source.refresh_from_db()
        self.assertIsNone(self.source.merged_into_id)
        self.assertFalse(SpareMergeAudit.objects.exists())
        self.assertEqual(self.client.get(self.confirm_url).status_code, 405)

    def test_apply_requires_reason_checkbox_and_keeps_financial_rows(self):
        """Требует отдельное согласие и причину, затем сохраняет количественные и денежные значения."""
        _, confirmation = self.preview()
        missing_consent = self.client.post(self.confirm_url, {'confirmation': confirmation, 'reason': 'Проверено'})
        self.assertIn('confirmed', missing_consent.context['form'].errors)
        missing_reason = self.client.post(self.confirm_url, {'confirmation': confirmation, 'confirmed': 'on'})
        self.assertIn('reason', missing_reason.context['form'].errors)
        self.assertFalse(SpareMergeAudit.objects.exists())
        before = list(Stock.objects.order_by('pk').values_list('pk', 'actual_balance', 'input_quantity', 'output_quantity', 'price'))
        response = self.client.post(self.confirm_url, {'confirmation': confirmation, 'confirmed': 'on',
                                                     'reason': 'Сверены маркировка и документы'})
        self.assertRedirects(response, reverse('spares:data_quality'))
        self.source.refresh_from_db()
        self.assertEqual(self.source.merged_into_id, self.target.pk)
        self.assertEqual(before, list(Stock.objects.order_by('pk').values_list('pk', 'actual_balance', 'input_quantity', 'output_quantity', 'price')))
        self.assertEqual(Stock.objects.get(pk=self.source_stock.pk).spare_id, self.target.pk)
        self.assertEqual(SpareMergeAudit.objects.get().reason, 'Сверены маркировка и документы')

    def test_blocked_skus_have_no_apply_control(self):
        """Объясняет конфликт артикулов и не предлагает кнопку опасного подтверждения."""
        self.target.sku, self.source.sku = 'MERGE-A', 'MERGE-B'
        self.target.save()
        self.source.save()
        response = self.client.post(self.url, {'target': self.target.pk, 'sources': [self.source.pk]})
        self.assertFalse(response.context['preview']['can_merge'])
        self.assertContains(response, 'Объединение заблокировано')
        self.assertNotContains(response, 'Подтвердить объединение')
        self.assertFalse(SpareMergeAudit.objects.exists())

    def test_category_warning_keeps_canonical_category_explicit(self):
        """Требует ручной сверки разных категорий и сохраняет категорию основной записи."""
        other = SpareCategory.objects.create(name='Другая категория объединения', code='merge-ui-other')
        self.source.category = other
        self.source.save(update_fields=['category'])
        response, confirmation = self.preview()
        self.assertTrue(response.context['preview']['warnings'])
        self.assertContains(response, self.category.name)
        self.assertContains(response, other.name)
        self.client.post(self.confirm_url, {'confirmation': confirmation, 'confirmed': 'on',
                                           'reason': 'Категории сверены; основная выбрана верно'})
        self.target.refresh_from_db()
        self.assertEqual(self.target.category_id, self.category.pk)

    def test_stale_and_forged_confirmations_require_new_preview(self):
        """Отклоняет подменённый токен и изменение остатка после предварительной сверки."""
        _, confirmation = self.preview()
        data = {'confirmation': confirmation, 'confirmed': 'on', 'reason': 'Сверено'}
        forged = self.client.post(self.confirm_url, {**data, 'confirmation': confirmation + 'x'})
        self.assertContains(forged, 'Нужна новая проверка', status_code=400)
        Stock.objects.filter(pk=self.source_stock.pk).update(actual_balance=5)
        stale = self.client.post(self.confirm_url, data)
        self.assertContains(stale, 'Нужна новая проверка', status_code=400)
        self.assertFalse(SpareMergeAudit.objects.exists())

    def test_operator_director_and_foreign_scope_are_denied(self):
        """Проверяет отдельное право, запрет директора с лишним разрешением и всю складскую область."""
        data = {'target': self.target.pk, 'sources': [self.source.pk]}
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        for user in (self.operator, self.director):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.client.post(self.url, data).status_code, 403)
            self.assertNotContains(self.client.get(reverse('spares:data_quality')), 'Проверить объединение')
        self.client.force_login(self.reviewer)
        foreign = Warehouses.objects.create(name='Чужой склад объединения')
        Stock.objects.filter(pk=self.source_stock.pk).update(warehouse=foreign)
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, foreign.name, status_code=403)
        self.assertFalse(SpareMergeAudit.objects.exists())

    def test_csrf_and_server_selection_checks_are_preserved(self):
        """Не принимает подтверждение без CSRF и не включает основную запись в список дублей."""
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.reviewer)
        self.assertEqual(client.post(self.url, {'target': self.target.pk, 'sources': [self.source.pk]}).status_code, 403)
        invalid = self.client.post(self.url, {'target': self.target.pk, 'sources': [self.target.pk]})
        self.assertIn('sources', invalid.context['form'].errors)
        _, confirmation = self.preview()
        self.assertEqual(client.post(self.confirm_url, {'confirmation': confirmation, 'confirmed': 'on', 'reason': 'Сверено'}).status_code, 403)
