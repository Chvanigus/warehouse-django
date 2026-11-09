"""Явные области ответственности обычных участников тестовых сценариев."""

from spares.models import WarehouseGroup


def assign_warehouses(user, *warehouses):
    """Назначает конкретные склады участнику, сохраняя его обычные ролевые разрешения."""
    group, _ = WarehouseGroup.objects.get_or_create(name=f'Тестовая область пользователя {user.pk}')
    group.responsible_users.add(user)
    group.warehouses.add(*warehouses)
    return group
