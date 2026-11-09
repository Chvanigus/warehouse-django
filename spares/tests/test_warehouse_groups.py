"""Проверки групп складского доступа и границ административного раздела."""

from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from django.urls import reverse

from spares.models import WarehouseGroup, Warehouses
from spares.warehouse_group_views import WarehouseGroupUpdateView
from spares.warehouse_roles import WAREHOUSE_ROLES


class WarehouseGroupManagementTests(TestCase):
    """Проверяет CRUD групп, явные назначения и актуальность полномочий."""

    @classmethod
    def setUpTestData(cls):
        """Создаёт штатные роли, сотрудников и две независимые складские области."""
        call_command('configure_warehouse_roles', stdout=StringIO())
        cls.roles = {key: Group.objects.get(name=name) for key, name in WAREHOUSE_ROLES.items()}
        cls.actor = get_user_model().objects.create_user(username='warehouse-group-admin')
        cls.actor.groups.add(cls.roles['admin'])
        cls.employee = get_user_model().objects.create_user(username='responsible-operator')
        cls.employee.groups.add(cls.roles['operator'])
        cls.other_employee = get_user_model().objects.create_user(username='other-responsible')
        cls.warehouse = Warehouses.objects.create(name='Основной склад')
        cls.other_warehouse = Warehouses.objects.create(name='Резервный склад')
        cls.group = WarehouseGroup.objects.create(name='Северные склады')
        cls.group.warehouses.add(cls.warehouse)
        cls.group.responsible_users.add(cls.employee)

    def test_non_administrators_cannot_view_or_change_groups(self):
        """Отказ проверяется для списка, создания, изменения и удаления, включая директора."""
        for role in ('operator', 'reviewer', 'director'):
            self.employee.groups.set([self.roles[role]])
            self.client.force_login(self.employee)
            for route, args in (
                ('groups', []), ('group_add', []), ('group_edit', [self.group.pk]),
                ('group_delete', [self.group.pk]),
            ):
                with self.subTest(role=role, route=route):
                    url = reverse(f'warehouse_admin:{route}', args=args)
                    self.assertEqual(self.client.get(url).status_code, 403)
                    self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.assertTrue(WarehouseGroup.objects.filter(pk=self.group.pk).exists())

    def test_manager_creates_updates_and_deletes_only_access_group(self):
        """CRUD меняет состав доступа, сохраняя склады и учётные записи."""
        self.client.force_login(self.actor)
        response = self.client.post(reverse('warehouse_admin:group_add'), {
            'name': 'Западные склады', 'warehouses': [self.other_warehouse.pk],
            'responsible_users': [self.employee.pk],
            'is_superuser': 'on', 'role': 'admin',
        })
        self.assertRedirects(response, reverse('warehouse_admin:groups'))
        created = WarehouseGroup.objects.get(name='Западные склады')
        self.assertEqual(list(created.warehouses.all()), [self.other_warehouse])
        self.assertEqual(list(created.responsible_users.all()), [self.employee])
        response = self.client.post(reverse('warehouse_admin:group_edit', args=[created.pk]), {
            'name': 'Общая группа', 'warehouses': [self.warehouse.pk, self.other_warehouse.pk],
            'responsible_users': [self.other_employee.pk],
        })
        self.assertRedirects(response, reverse('warehouse_admin:groups'))
        created.refresh_from_db()
        self.assertEqual(set(created.warehouses.all()), {self.warehouse, self.other_warehouse})
        self.assertEqual(list(created.responsible_users.all()), [self.other_employee])
        self.employee.refresh_from_db()
        self.assertFalse(self.employee.is_superuser)
        self.assertEqual(list(self.employee.groups.all()), [self.roles['operator']])
        self.assertEqual(self.client.get(reverse('warehouse_admin:group_delete', args=[created.pk])).status_code, 200)
        self.assertTrue(WarehouseGroup.objects.filter(pk=created.pk).exists())
        response = self.client.post(reverse('warehouse_admin:group_delete', args=[created.pk]))
        self.assertRedirects(response, reverse('warehouse_admin:groups'))
        self.assertFalse(WarehouseGroup.objects.filter(pk=created.pk).exists())
        self.assertTrue(Warehouses.objects.filter(pk=self.warehouse.pk).exists())
        self.assertTrue(get_user_model().objects.filter(pk=self.employee.pk).exists())

    def test_inactive_new_responsible_cannot_be_assigned(self):
        """Отключённый пользователь не получает новое назначение подделанным POST."""
        inactive = get_user_model().objects.create_user(username='inactive-unassigned', is_active=False)
        self.client.force_login(self.actor)
        response = self.client.post(reverse('warehouse_admin:group_edit', args=[self.group.pk]), {
            'name': self.group.name, 'warehouses': [self.warehouse.pk], 'responsible_users': [inactive.pk],
        })
        self.assertIn('responsible_users', response.context['form'].errors)
        self.assertEqual(list(self.group.responsible_users.all()), [self.employee])

    def test_previously_assigned_inactive_employee_stays_visible(self):
        """Редактирование имени группы не снимает назначение отключённого сотрудника молча."""
        self.employee.is_active = False
        self.employee.save(update_fields=['is_active'])
        self.client.force_login(self.actor)
        response = self.client.get(reverse('warehouse_admin:group_edit', args=[self.group.pk]))
        self.assertContains(response, 'responsible-operator (отключён)')
        response = self.client.post(reverse('warehouse_admin:group_edit', args=[self.group.pk]), {
            'name': 'Новое имя', 'warehouses': [self.warehouse.pk], 'responsible_users': [self.employee.pk],
        })
        self.assertRedirects(response, reverse('warehouse_admin:groups'))
        self.assertEqual(list(self.group.responsible_users.all()), [self.employee])

    def test_role_revocation_blocks_cached_group_modification(self):
        """Повторная проверка прав блокирует сохранение после снятия административной роли."""
        stale_actor = get_user_model().objects.get(pk=self.actor.pk)
        self.assertTrue(stale_actor.has_perm('spares.manage_warehouse_users'))
        self.actor.groups.set([self.roles['operator']])
        url = reverse('warehouse_admin:group_edit', args=[self.group.pk])
        request = RequestFactory().post(url, {'name': 'Подмена'})
        request.user = stale_actor
        with self.assertRaises(PermissionDenied):
            WarehouseGroupUpdateView.as_view()(request, pk=self.group.pk)
        self.group.refresh_from_db()
        self.assertEqual(self.group.name, 'Северные склады')

    def test_user_list_shows_warehouse_scope_and_unassigned_users(self):
        """Область доступа читается непосредственно из назначенных групп складов."""
        self.client.force_login(self.actor)
        response = self.client.get(reverse('warehouse_admin:users'))
        self.assertContains(response, 'Северные склады')
        self.assertContains(response, 'Основной склад')
        self.assertContains(response, self.other_employee.username)
        self.assertContains(response, 'Склады не назначены')

    def test_user_forms_assign_role_and_warehouse_groups_in_one_flow(self):
        """Создание и изменение сотрудника одновременно задают роль и область доступа."""
        self.client.force_login(self.actor)
        password = 'created-with-scope-746'
        response = self.client.post(reverse('warehouse_admin:add'), {
            'username': 'scoped-new-user', 'first_name': 'Ответственный', 'is_active': 'on',
            'role': 'operator', 'warehouse_groups': [self.group.pk],
            'password1': password, 'password2': password,
        })
        self.assertRedirects(response, reverse('warehouse_admin:users'))
        account = get_user_model().objects.get(username='scoped-new-user')
        self.assertEqual(list(account.groups.all()), [self.roles['operator']])
        self.assertEqual(list(account.responsible_warehouse_groups.all()), [self.group])
        form = self.client.get(reverse('warehouse_admin:edit', args=[account.pk])).context['form']
        self.assertEqual(list(form.initial['warehouse_groups']), [self.group])
        other_group = WarehouseGroup.objects.create(name='Другая область')
        other_group.warehouses.add(self.other_warehouse)
        response = self.client.post(reverse('warehouse_admin:edit', args=[account.pk]), {
            'first_name': 'Ответственный', 'is_active': 'on',
            'role': 'reviewer', 'warehouse_groups': [other_group.pk],
        })
        self.assertRedirects(response, reverse('warehouse_admin:users'))
        account.refresh_from_db()
        self.assertEqual(list(account.groups.all()), [self.roles['reviewer']])
        self.assertEqual(list(account.responsible_warehouse_groups.all()), [other_group])
        self.assertTrue(account.check_password(password))
