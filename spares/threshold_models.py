"""Минимальные остатки и сравнение с доступным количеством всех ценовых партий."""

from decimal import Decimal

from django.apps import apps
from django.core.validators import MinValueValidator
from django.db import models, router, transaction
from django.db.models import F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Round
from django.db.models.lookups import IsNull
from .database_lock import lock_warehouse_writes
from .validators import require_active_spare


class StockMinimumQuerySet(models.QuerySet):
    """Запрос порогов с расчётом доступного остатка и отбором недостач."""

    def with_available(self):
        """Добавить сумму остатков по запчасти, фирме, складу и единице."""
        stock = apps.get_model('spares', 'Stock')
        totals = (
            stock.objects.filter(
                spare_id=OuterRef('spare_id'),
                company_id=OuterRef('company_id'),
                warehouse_id=OuterRef('warehouse_id'),
            )
            .filter(
                Q(measure_id=OuterRef('measure_id'))
                | Q(IsNull(OuterRef('measure_id'), True), measure__isnull=True),
            )
            .order_by()
            .values('spare_id')
            .annotate(total=Round(Sum('actual_balance'), precision=2))
            .values('total')
        )
        return self.annotate(available=Coalesce(
            Subquery(totals), Value(Decimal('0.00')),
            output_field=models.DecimalField(max_digits=24, decimal_places=2),
        ))

    def below_minimum(self):
        """Отобрать пороги, по которым доступное количество меньше минимума."""
        return self.filter(available__lt=F('minimum'))


class StockMinimum(models.Model):
    """Минимум запаса по позиции без разделения на цены."""

    spare = models.ForeignKey('spares.Spares', on_delete=models.PROTECT, verbose_name='Запчасть')
    company = models.ForeignKey('spares.Company', on_delete=models.PROTECT, verbose_name='Фирма')
    warehouse = models.ForeignKey('spares.Warehouses', on_delete=models.PROTECT, verbose_name='Склад')
    measure = models.ForeignKey(
        'spares.MeasureMeasurement', on_delete=models.PROTECT, blank=True, null=True,
        verbose_name='Единица измерения',
        help_text='Если оставить пустым, в расчёт войдут только остатки без единицы измерения.',
    )
    minimum = models.DecimalField(
        max_digits=15, decimal_places=2, verbose_name='Минимальный остаток',
        validators=[MinValueValidator(Decimal('0.01'))],
    )

    objects = StockMinimumQuerySet.as_manager()

    def save(self, *args, **kwargs):
        """Не создаёт правило для архивной запчасти после устаревшей формы или прямого вызова."""
        using = kwargs.get('using') or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            lock_warehouse_writes(using)
            update_fields = kwargs.get('update_fields')
            spare_id = self.spare_id
            if self.pk and update_fields is not None and not {'spare', 'spare_id'}.intersection(update_fields):
                spare_id = type(self).objects.using(using).filter(pk=self.pk).values_list('spare_id', flat=True).first()
            require_active_spare(spare_id, using)
            return super().save(*args, **kwargs)

    def __str__(self):
        """Вернуть подпись порога с запчастью, складом, фирмой и единицей."""
        unit = f' ({self.measure})' if self.measure_id else ''
        return f'{self.spare} · {self.warehouse} · {self.company}{unit}'

    class Meta:
        """Задать ограничения положительности и уникальности порога, в том числе без единицы."""

        verbose_name = 'Минимальный остаток'
        verbose_name_plural = 'Минимальные остатки'
        constraints = [
            models.UniqueConstraint(
                fields=('spare', 'company', 'warehouse', 'measure'),
                condition=Q(measure__isnull=False), name='stock_minimum_with_measure',
                violation_error_message='Минимум для этой позиции уже задан.',
            ),
            models.UniqueConstraint(
                fields=('spare', 'company', 'warehouse'),
                condition=Q(measure__isnull=True), name='stock_minimum_without_measure',
                violation_error_message='Минимум для этой позиции уже задан.',
            ),
            models.CheckConstraint(condition=Q(minimum__gt=0), name='stock_minimum_positive'),
        ]
