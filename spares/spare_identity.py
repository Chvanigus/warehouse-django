"""Защита имён активной номенклатуры и служебное архивирование при объединении."""

from collections import defaultdict

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import ProtectedError, Q

from .database_lock import lock_warehouse_writes


IDENTITY_FIELDS = {
    'id', 'pk', 'name', 'sku', 'name_key', 'name_guard', 'legacy_name_collision', 'merged_into', 'merged_into_id',
}
DUPLICATE_NAME_MESSAGE = 'Запчасть с таким названием уже существует. Выберите существующую запись или откройте объединение дублей.'
ARCHIVED_ALIAS_NAME_MESSAGE = 'Это название сохранено у объединённой запчасти. Выберите её основную запись.'


def identity_queryset(using):
    """Создать внутренний запрос без публичных запретов на служебные поля идентичности."""
    return models.QuerySet(model=apps.get_model('spares', 'Spares'), using=using)


def refresh_name_guards(keys, using='default'):
    """Оставить один уникальный держатель имени среди сохранившихся старых дублей."""
    keys = set(keys)
    if not keys:
        return
    with transaction.atomic(using=using):
        lock_warehouse_writes(using)
        queryset = identity_queryset(using).filter(merged_into__isnull=True, name_key__in=keys)
        groups = defaultdict(list)
        for pk, key in queryset.order_by('pk').values_list('pk', 'name_key'):
            groups[key].append(pk)
        for key, ids in groups.items():
            identity_queryset(using).filter(pk__in=ids).update(name_guard=None, legacy_name_collision=True)
            identity_queryset(using).filter(pk=ids[0]).update(name_guard=key, legacy_name_collision=False)


def archive_spares(source_ids, target_id, using='default'):
    """Архивировать проверенные сервисом источники и перенаправить прежние алиасы прямо к цели.

    Сервис объединения обязан предварительно проверить права, ссылки и коллизии.
    Этот низкоуровневый помощник не меняет названия, артикулы, категории или документы.
    """
    source_ids = set(source_ids)
    if not source_ids or target_id in source_ids:
        raise ValidationError('Выберите отдельную основную запись и хотя бы один источник.')
    with transaction.atomic(using=using):
        lock_warehouse_writes(using)
        queryset = identity_queryset(using)
        rows = list(queryset.select_for_update().filter(pk__in=source_ids | {target_id}).order_by('pk'))
        current = {row.pk: row for row in rows}
        if set(current) != source_ids | {target_id} or any(row.merged_into_id is not None for row in rows):
            raise ValidationError('Участник объединения отсутствует или уже объединён. Обновите предпросмотр.')
        keys = {current[pk].name_key for pk in source_ids}
        aliases = queryset.filter(merged_into_id__in=source_ids)
        alias_ids = list(aliases.values_list('pk', flat=True))
        queryset.filter(pk__in=source_ids | set(alias_ids)).update(
            merged_into_id=target_id, name_guard=None, legacy_name_collision=False,
        )
        refresh_name_guards(keys, using)


class SpareQuerySet(models.QuerySet):
    """Разрешает массовую загрузку корректных записей, закрывая обход защиты имени."""

    def active(self):
        """Выбрать только записи, доступные для новых складских операций."""
        return self.filter(merged_into__isnull=True)

    def update(self, **kwargs):
        """Запретить массовую правку идентичности без проверок модели и объединения."""
        if IDENTITY_FIELDS.intersection(kwargs):
            raise ValidationError('Название меняется через сохранение записи; объединение — через специальный сервис.')
        return super().update(**kwargs)

    def update_or_create(self, defaults=None, create_defaults=None, **kwargs):
        """Взять общую блокировку до встроенной блокировки строки в update_or_create."""
        with transaction.atomic(using=self.db):
            lock_warehouse_writes(self.db)
            return super().update_or_create(defaults=defaults, create_defaults=create_defaults, **kwargs)

    def bulk_create(self, objs, batch_size=None, ignore_conflicts=False, update_conflicts=False,
                    update_fields=None, unique_fields=None):
        """Проверить все новые имена под общей блокировкой до одной пакетной вставки."""
        objs = list(objs)
        if ignore_conflicts or update_conflicts:
            raise ValidationError('Загрузка запчастей с подавлением или перезаписью конфликтов запрещена.')
        if not objs:
            return []
        with transaction.atomic(using=self.db):
            lock_warehouse_writes(self.db)
            keys = set()
            for obj in objs:
                obj.prepare_new_identity()
                if obj.name_key in keys:
                    raise ValidationError({'name': DUPLICATE_NAME_MESSAGE})
                keys.add(obj.name_key)
            if self.active().filter(name_key__in=keys).exists():
                raise ValidationError({'name': DUPLICATE_NAME_MESSAGE})
            if self.filter(merged_into__isnull=False, name_key__in=keys).exists():
                raise ValidationError({'name': ARCHIVED_ALIAS_NAME_MESSAGE})
            return super().bulk_create(objs, batch_size=batch_size)

    def bulk_update(self, objs, fields, batch_size=None):
        """Разрешить пакетную правку категорий, но требовать save() для изменения имени."""
        if IDENTITY_FIELDS.intersection(fields):
            raise ValidationError('Пакетная правка названий и состояния объединения запрещена; сохраните записи отдельно.')
        return super().bulk_update(objs, fields, batch_size=batch_size)

    def delete(self):
        """Не удалять алиасы и восстановить держателей имён после удаления активных записей."""
        with transaction.atomic(using=self.db):
            lock_warehouse_writes(self.db)
            if self.filter(merged_into__isnull=False).exists():
                raise ProtectedError('Объединённые записи сохраняются для истории.', set())
            keys = set(self.values_list('name_key', flat=True))
            result = super().delete()
            refresh_name_guards(keys, self.db)
            return result
