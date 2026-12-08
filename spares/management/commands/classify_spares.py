"""Проверяемое назначение категорий без изменения остатков и документов."""

from collections import Counter
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from spares.classification import CATEGORY_NAMES, CLASSIFIER_VERSION, classify_name, classify_records
from spares.models import SpareCategory, Spares


class Command(BaseCommand):
    """По умолчанию только отчёт; запись категорий требует явного --apply."""

    help = 'Анализирует категории запчастей; --apply назначает их без изменения ID и складских данных.'

    def add_arguments(self, parser):
        """Предложить безопасный анализ экспорта или явно запрошенную запись в базу."""
        parser.add_argument('--apply', action='store_true', help='Записать автоматические категории в базу.')
        parser.add_argument('--input', type=Path, help='JSON-экспорт id/name/sku; только анализ без доступа к базе.')
        parser.add_argument('--report', type=Path, help='Сохранить подробный JSON-отчёт в UTF-8.')

    def handle(self, *args, **options):
        """Собрать предложения, защитить ручные назначения и выдать подробный результат."""
        if options['input'] and options['apply']:
            raise CommandError('--input совместим только с анализом; уберите --apply.')
        if options['input']:
            try:
                payload = json.loads(options['input'].read_text(encoding='utf-8-sig'))
                records = payload.get('spares', payload.get('records')) if isinstance(payload, dict) else payload
                if not isinstance(records, list):
                    raise ValueError('ожидается список запчастей')
                rows, counts = classify_records(records)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise CommandError(f'Не удалось прочитать экспорт: {error}') from error
            report = {
                'version': CLASSIFIER_VERSION, 'mode': 'export-analysis', 'total': len(rows),
                'counts': counts, 'rows': rows,
            }
        else:
            with transaction.atomic():
                queryset = Spares.objects.active().select_related('category').order_by('pk')
                if options['apply']:
                    # Только строки Spares: nullable join нельзя блокировать в PostgreSQL.
                    queryset = queryset.select_for_update(of=('self',))
                rows, counts = [], Counter()
                changes, preserved = 0, 0
                categories = dict(SpareCategory.objects.values_list('code', 'pk'))
                if options['apply'] and set(CATEGORY_NAMES) - categories.keys():
                    raise CommandError('Отсутствуют системные категории. Сначала примените миграцию 0044.')
                for spare in queryset:
                    result = classify_name(spare.name)
                    category_code = spare.category.code if spare.category_id else None
                    manual = spare.category_source == 'manual' or (
                        spare.category_source != 'auto' and category_code not in (None, 'unknown')
                    )
                    target = {
                        'category_id': categories.get(result.code), 'category_source': 'auto',
                        'category_confidence': result.confidence, 'category_needs_review': True,
                        'category_rule': result.reason,
                    }
                    changed = not manual and any(getattr(spare, field) != value for field, value in target.items())
                    if manual:
                        preserved += 1
                    elif changed:
                        changes += 1
                        if options['apply']:
                            Spares.objects.filter(pk=spare.pk).update(**target)
                    counts[category_code or 'unknown' if manual else result.code] += 1
                    rows.append({
                        'id': spare.pk, 'name': spare.name, 'sku': spare.sku,
                        'category_code': category_code if manual else result.code,
                        'category': spare.category_name if manual else CATEGORY_NAMES[result.code],
                        'confidence': str(spare.category_confidence if manual else result.confidence),
                        'needs_review': spare.category_needs_review if manual else True,
                        'reason': 'manual-preserved' if manual else result.reason,
                        'action': 'preserved' if manual else 'changed' if changed else 'unchanged',
                    })
                report = {
                    'version': CLASSIFIER_VERSION, 'mode': 'apply' if options['apply'] else 'dry-run',
                    'total': len(rows), 'changes': changes, 'manual_preserved': preserved,
                    'counts': dict(sorted(counts.items())), 'rows': rows,
                }
        if options['report']:
            try:
                options['report'].write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            except OSError as error:
                raise CommandError(f'Не удалось записать отчёт: {error}') from error
        self.stdout.write(
            f"Режим: {report['mode']}. Всего: {report['total']}. "
            f"Изменений: {report.get('changes', 0)}. Ручных назначений сохранено: {report.get('manual_preserved', 0)}."
        )
        for code, count in report['counts'].items():
            self.stdout.write(f'{CATEGORY_NAMES.get(code, code)}: {count}')
        if not options['apply']:
            self.stdout.write('База не изменена. Автоматические категории требуют проверки.')
