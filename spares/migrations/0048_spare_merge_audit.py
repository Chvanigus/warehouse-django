"""Добавляет журнал проверенных объединений без изменения складских количеств."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    """Сохраняет постоянную историю основных и архивных идентификаторов запчастей."""

    dependencies = [
        ('spares', '0047_spare_name_guards'), migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.CreateModel(
        name='SpareMergeAudit',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('actor_name', models.CharField(max_length=150, verbose_name='Имя автора при объединении')),
            ('reason', models.CharField(max_length=500, verbose_name='Причина объединения')),
            ('snapshot', models.JSONField(editable=False, verbose_name='Снимок объединения')),
            ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='Время объединения')),
            ('actor', models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+',
                to=settings.AUTH_USER_MODEL, verbose_name='Автор',
            )),
            ('target', models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name='merge_audits',
                to='spares.spares', verbose_name='Основная запчасть',
            )),
        ],
        options={
            'default_permissions': ('view',), 'ordering': ('-created_at', '-pk'),
            'verbose_name': 'Объединение запчастей', 'verbose_name_plural': 'Объединения запчастей',
        },
    )]
