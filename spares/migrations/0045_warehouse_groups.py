"""Создание групп складов и связей ответственных пользователей."""
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    """Добавляет область ответственности без изменения существующих складских данных."""
    dependencies = [('spares', '0044_spare_categories'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [migrations.CreateModel(
        name='WarehouseGroup',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('name', models.CharField('Название', max_length=150, unique=True)),
            ('description', models.TextField('Описание', blank=True)),
            ('warehouses', models.ManyToManyField(related_name='warehouse_groups', to='spares.warehouses', verbose_name='Склады')),
            ('responsible_users', models.ManyToManyField(blank=True, related_name='responsible_warehouse_groups', to=settings.AUTH_USER_MODEL, verbose_name='Ответственные')),
        ],
        options={'ordering': ('name', 'pk'), 'verbose_name': 'Группа складов', 'verbose_name_plural': 'Группы складов'},
    )]
