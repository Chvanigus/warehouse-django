"""Явное воспроизведение старых коллизий миграции без ослабления обычной загрузки данных."""

from django.db import models, transaction

from spares.models import Spares


def create_legacy_spares(records, using='default'):
    """Создать только для тестов строки в состоянии исторических дублей после миграции."""
    objects = [Spares(**record) for record in records]
    with transaction.atomic(using=using):
        occupied = set(Spares.objects.using(using).active().values_list('name_key', flat=True))
        for obj in objects:
            obj.prepare_new_identity()
            if obj.name_key in occupied:
                obj.name_guard = None
                obj.legacy_name_collision = True
            occupied.add(obj.name_key)
        return models.QuerySet(model=Spares, using=using).bulk_create(objects)


def legacy_spare(**fields):
    """Добавить одну явно историческую строку для теста анализа или объединения дублей."""
    return create_legacy_spares([fields])[0]
