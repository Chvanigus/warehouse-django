"""Отчёт о кандидатах в дубли без объединения запчастей или движения количества."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from spares.classification import find_name_duplicates
from spares.models import Spares, Stock


def stock_duplicate_groups(records):
    """Сравнить только полный ключ остатка, сохранив все ID и отдельные количества."""
    grouped = defaultdict(list)
    for record in records:
        key = tuple(
            Decimal(str(record[field])) if field == 'price' else record.get(field)
            for field in Stock.key_fields
        )
        grouped[key].append(record)
    return [
        {'key': dict(zip(Stock.key_fields, key)), 'items': items}
        for key, items in grouped.items() if len(items) > 1
    ]


class Command(BaseCommand):
    """Разделяет одноимённые запчасти и совпадения полного складского ключа."""

    help = 'Только отчёт: точные/нормализованные имена и полные ключи остатков; никаких объединений.'

    def add_arguments(self, parser):
        """Разрешить анализ JSON-экспорта и сохранение полного отчёта."""
        parser.add_argument('--input', type=Path, help='JSON-список запчастей или объект spares/stocks.')
        parser.add_argument('--report', type=Path, help='Подробный JSON-отчёт в UTF-8.')

    def handle(self, *args, **options):
        """Показать группы для ручной сверки, не исправляя исторические записи."""
        try:
            if options['input']:
                payload = json.loads(options['input'].read_text(encoding='utf-8-sig'))
                records = payload.get('spares', payload.get('records')) if isinstance(payload, dict) else payload
                stocks = payload.get('stocks') if isinstance(payload, dict) else None
                if not isinstance(records, list):
                    raise ValueError('ожидается список запчастей')
            else:
                records = list(Spares.objects.active().order_by('pk').values('id', 'name', 'sku'))
                stocks = list(Stock.objects.order_by('pk').values(
                    'id', *Stock.key_fields, 'input_quantity', 'output_quantity', 'actual_balance',
                ))
            report = find_name_duplicates(records)
            report.update(
                total_spares=len(records), stock_keys_analyzed=stocks is not None,
                stock_keys=stock_duplicate_groups(stocks) if stocks is not None else [],
                note='Совпадение названия — только кандидат. Разные артикулы, цены, фирмы, склады и единицы '
                     'измерения могут обозначать разные позиции. ID, документы и количества не изменены.',
            )
            if options['report']:
                options['report'].write_text(
                    json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8',
                )
        except (OSError, ValueError, KeyError, TypeError, InvalidOperation) as error:
            raise CommandError(f'Не удалось подготовить отчёт: {error}') from error
        self.stdout.write(f"Запчастей: {len(records)}. Групп точных имён: {len(report['exact_name'])}. "
                          f"Групп нормализованных имён: {len(report['normalized_name'])}.")
        self.stdout.write(
            f"Групп полного складского ключа: {len(report['stock_keys'])}."
            if stocks is not None else 'Складские ключи не анализировались: в экспорте нет stocks.'
        )
        self.stdout.write(report['note'])
