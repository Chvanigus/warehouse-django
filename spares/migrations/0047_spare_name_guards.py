"""Защита новых имён без удаления или переименования прежних конфликтующих записей."""

import hashlib
import unicodedata

import django.db.models.deletion
from django.db import migrations, models


def populate_name_guards(apps, schema_editor):
    """Зафиксировать ключи и одного держателя на группу, сохранив все прежние ID и имена."""
    spare = apps.get_model('spares', 'Spares')
    using = schema_editor.connection.alias
    occupied, rows = set(), []
    for pk, name in spare.objects.using(using).order_by('pk').values_list('pk', 'name').iterator():
        normalized = ' '.join(unicodedata.normalize('NFKC', name or '').casefold().replace('ё', 'е').split())
        key = hashlib.sha256(normalized.encode('utf-8')).hexdigest()
        duplicate = key in occupied
        rows.append(spare(pk=pk, name_key=key, name_guard=None if duplicate else key,
                          legacy_name_collision=duplicate))
        occupied.add(key)
    spare.objects.using(using).bulk_update(rows, ['name_key', 'name_guard', 'legacy_name_collision'], batch_size=500)


class Migration(migrations.Migration):
    """Добавить архивные связи и уникальный держатель активного нормализованного имени."""

    dependencies = [('spares', '0046_request_warehouse_scopes')]

    operations = [
        migrations.AddField(
            model_name='spares', name='merged_into',
            field=models.ForeignKey(
                'spares.spares', null=True, blank=True, editable=False,
                on_delete=django.db.models.deletion.PROTECT, related_name='merged_aliases',
                verbose_name='Объединена с запчастью',
            ),
        ),
        migrations.AddField(
            model_name='spares', name='name_key',
            field=models.CharField(max_length=64, editable=False, db_index=True, default=''), preserve_default=False,
        ),
        migrations.AddField(
            model_name='spares', name='name_guard',
            field=models.CharField(max_length=64, null=True, blank=True, editable=False),
        ),
        migrations.AddField(
            model_name='spares', name='legacy_name_collision',
            field=models.BooleanField(default=False, editable=False, verbose_name='Старый дубль названия'),
        ),
        migrations.RunPython(populate_name_guards, migrations.RunPython.noop),
        migrations.AlterModelOptions(
            name='spares', options={
                'verbose_name': 'Запчасть', 'verbose_name_plural': 'Запчасти', 'base_manager_name': 'objects',
                'permissions': [('merge_spares', 'Может объединять дубли запчастей')],
            },
        ),
        migrations.AddConstraint(
            model_name='spares',
            constraint=models.UniqueConstraint(fields=('name_guard',), name='spare_active_name_guard_unique'),
        ),
        migrations.AddConstraint(
            model_name='spares',
            constraint=models.CheckConstraint(condition=~models.Q(name_key=''), name='spare_name_key_nonempty'),
        ),
        migrations.AddConstraint(
            model_name='spares',
            constraint=models.CheckConstraint(condition=(
                models.Q(merged_into__isnull=False, name_guard__isnull=True, legacy_name_collision=False)
                | models.Q(merged_into__isnull=True, name_guard__isnull=True, legacy_name_collision=True)
                | models.Q(merged_into__isnull=True, name_guard__isnull=False,
                           legacy_name_collision=False, name_guard=models.F('name_key'))
            ), name='spare_name_guard_state'),
        ),
        migrations.AddConstraint(
            model_name='spares',
            constraint=models.CheckConstraint(condition=~models.Q(merged_into=models.F('pk')), name='spare_merge_not_self'),
        ),
    ]
