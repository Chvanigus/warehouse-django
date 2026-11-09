"""Категории и проверяемая классификация без изменения идентичности запчастей."""

import django.db.models.deletion
from django.db import migrations, models


# Этот список зафиксирован в миграции: будущие правила не изменяют её результат.
CATEGORIES = (
    ('unknown', 'Не определено'),
    ('filters', 'Фильтры'),
    ('engine', 'Двигатель'),
    ('fuel', 'Топливная система'),
    ('cooling', 'Система охлаждения'),
    ('lubrication', 'Система смазки'),
    ('transmission', 'Трансмиссия'),
    ('brakes', 'Тормозная система'),
    ('suspension', 'Подвеска и ходовая часть'),
    ('steering', 'Рулевое управление'),
    ('electrical', 'Электрооборудование и освещение'),
    ('body', 'Кабина, кузов и оснащение'),
    ('wheels', 'Колёса и шины'),
    ('hydraulics', 'Гидравлика'),
    ('pneumatics', 'Пневматика'),
    ('fasteners', 'Крепёж'),
    ('seals_bearings', 'Подшипники и уплотнения'),
    ('belts_hoses', 'Ремни, рукава и шланги'),
    ('fluids', 'Масла, жидкости и смазки'),
    ('tools', 'Инструмент и оборудование'),
    ('consumables', 'Расходные материалы'),
    ('agricultural', 'Сельхозтехника и рабочие органы'),
    ('mechanical', 'Механические детали и привод'),
    ('fittings', 'Соединения и фитинги'),
)


def seed_categories(apps, schema_editor):
    """Явно пометить прежние запчасти как неопределённые, не угадывая категорию."""
    category = apps.get_model('spares', 'SpareCategory')
    spare = apps.get_model('spares', 'Spares')
    using = schema_editor.connection.alias
    for code, name in CATEGORIES:
        category.objects.using(using).get_or_create(code=code, defaults={'name': name, 'is_system': True})
    unknown = category.objects.using(using).get(code='unknown')
    spare.objects.using(using).filter(category_id__isnull=True).update(
        category_id=unknown.pk, category_needs_review=True,
    )


class Migration(migrations.Migration):
    """Добавить справочник категорий и сведения об источнике назначения."""

    dependencies = [('spares', '0043_active_operation_date_indexes')]

    operations = [
        migrations.CreateModel(
            name='SpareCategory',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=255, unique=True, verbose_name='Название')),
                ('code', models.SlugField(editable=False, max_length=64, unique=True)),
                ('is_system', models.BooleanField(default=False, editable=False)),
            ],
            options={
                'verbose_name': 'Категория запчастей', 'verbose_name_plural': 'Категории запчастей',
                'ordering': ('name', 'pk'),
            },
        ),
        migrations.AddField(
            model_name='spares', name='category',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name='spares', to='spares.sparecategory', verbose_name='Категория',
            ),
        ),
        migrations.AddField(
            model_name='spares', name='category_source',
            field=models.CharField(
                blank=True, choices=[('manual', 'Вручную'), ('auto', 'Автоматически')],
                editable=False, max_length=8, verbose_name='Источник категории',
            ),
        ),
        migrations.AddField(
            model_name='spares', name='category_confidence',
            field=models.DecimalField(
                blank=True, decimal_places=2, editable=False, max_digits=3,
                null=True, verbose_name='Уверенность классификации',
            ),
        ),
        migrations.AddField(
            model_name='spares', name='category_needs_review',
            field=models.BooleanField(default=True, verbose_name='Проверить категорию'),
        ),
        migrations.AddField(
            model_name='spares', name='category_rule',
            field=models.CharField(blank=True, editable=False, max_length=100, verbose_name='Правило категории'),
        ),
        migrations.RunPython(seed_categories, migrations.RunPython.noop),
    ]
