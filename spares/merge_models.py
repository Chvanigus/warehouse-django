"""Неизменяемый журнал ручного объединения справочных запчастей."""

from django.conf import settings
from django.db import models


class SpareMergeAudit(models.Model):
    """Сохраняет автора, исходные идентификаторы и проверенный снимок переноса ссылок."""

    target = models.ForeignKey(
        'spares.Spares', on_delete=models.PROTECT, related_name='merge_audits', verbose_name='Основная запчасть',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+', verbose_name='Автор',
    )
    actor_name = models.CharField(max_length=150, verbose_name='Имя автора при объединении')
    reason = models.CharField(max_length=500, verbose_name='Причина объединения')
    snapshot = models.JSONField(verbose_name='Снимок объединения', editable=False)
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Время объединения')

    class Meta:
        """Оставляет журнал доступным только для просмотра и сохраняет порядок событий."""

        default_permissions = ('view',)
        ordering = ('-created_at', '-pk')
        verbose_name = 'Объединение запчастей'
        verbose_name_plural = 'Объединения запчастей'

    def __str__(self):
        """Возвращает номер события и основной идентификатор справочника."""
        return f'Объединение № {self.pk} → {self.target_id}'
