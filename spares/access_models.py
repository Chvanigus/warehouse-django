"""Группы складов и ответственные сотрудники, отдельно от ролей авторизации."""
from django.conf import settings
from django.db import models


class WarehouseGroup(models.Model):
    """Объединяет склады и назначает сотрудников, ответственных за их данные."""
    name = models.CharField('Название', max_length=150, unique=True)
    description = models.TextField('Описание', blank=True)
    warehouses = models.ManyToManyField('spares.Warehouses', related_name='warehouse_groups', verbose_name='Склады')
    responsible_users = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='responsible_warehouse_groups', blank=True, verbose_name='Ответственные')

    class Meta:
        """Задаёт порядок и русскоязычные названия групп складов."""
        ordering = ('name', 'pk')
        verbose_name = 'Группа складов'
        verbose_name_plural = 'Группы складов'

    def __str__(self):
        """Возвращает название группы для списков и форм."""
        return self.name
