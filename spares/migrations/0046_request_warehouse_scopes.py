"""Фиксирует области складских заявок по сохранённым снимкам исходных реквизитов."""

from django.db import migrations, models


def backfill_request_scopes(apps, schema_editor):
    """Заполняет только однозначно определённые склады; повреждённые заявки остаются без области."""
    request_model = apps.get_model('spares', 'StockRequest')
    stock_model = apps.get_model('spares', 'Stock')
    warehouse_model = apps.get_model('spares', 'Warehouses')
    using = schema_editor.connection.alias
    warehouses = set(warehouse_model.objects.using(using).values_list('pk', flat=True))
    stocks = dict(stock_model.objects.using(using).values_list('pk', 'warehouse_id'))

    def identifier(value):
        """Проверяет положительный целочисленный ключ из исторического снимка."""
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError
        result = int(value)
        if result <= 0 or str(value).strip() != str(result):
            raise ValueError
        return result

    through = request_model.warehouses.through
    for request in request_model.objects.using(using).all().iterator():
        payload = request.payload
        try:
            if not isinstance(payload, dict):
                continue
            if request.kind == 'receipt':
                ids = {identifier(payload['warehouse'])}
            elif request.kind == 'receipt_invoice':
                ids = {identifier(payload['header']['warehouse'])}
            elif request.kind == 'writeoff':
                ids = {stocks[identifier(payload['spares_list'])]}
            elif request.kind == 'transfer':
                ids = {stocks[identifier(payload['source'])], identifier(payload['destination'])}
            else:
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if ids <= warehouses:
            through.objects.using(using).bulk_create([
                through(stockrequest_id=request.pk, warehouses_id=pk) for pk in sorted(ids)
            ])


class Migration(migrations.Migration):
    """Добавляет канонические связи заявки со складами и заполняет старые данные."""

    dependencies = [('spares', '0045_warehouse_groups')]
    operations = [
        migrations.AddField(
            model_name='stockrequest', name='warehouses',
            field=models.ManyToManyField(
                blank=True, editable=False, related_name='stock_requests',
                to='spares.warehouses', verbose_name='Склады заявки',
            ),
        ),
        migrations.RunPython(backfill_request_scopes, migrations.RunPython.noop),
    ]
