"""Проверяемая пакетная обработка точных дублей справочника."""

from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from spares.database_lock import lock_warehouse_writes
from spares.models import Spares
from spares.name_normalization import normalize_spare_name
from spares.spare_merge_services import MAX_MERGE_SOURCES, REFERENCE_MODELS, merge_spares, preview_spare_merge


def specific_name(name):
    """Ищет размер, дробный или составной номер как признак конкретной детали."""
    normalized = normalize_spare_name(name)
    return bool(re.search(r'\d+[.,/-]\d+|\d+\s*[xх×]\s*\d+', normalized))


def build_plan(actor):
    """Проверяет целые группы, выбирая основную запись по артикулу и категории."""
    groups = defaultdict(list)
    for spare in Spares.objects.active().select_related('category').order_by('pk').iterator(chunk_size=500):
        groups[spare.name_key].append(spare)
    candidates, blocked = [], []
    for entries in groups.values():
        if len(entries) < 2:
            continue
        if len(entries) > MAX_MERGE_SOURCES + 1:
            blocked.append({'ids': [entry.pk for entry in entries], 'reason': 'Группа превышает лимит объединения.'})
            continue
        canonical = min(entries, key=lambda row: (
            not bool(row.category_id and row.category.code != 'unknown'), not bool(row.sku),
            row.category_needs_review, row.pk,
        ))
        source_ids = [entry.pk for entry in entries if entry.pk != canonical.pk]
        preview = preview_spare_merge(target_id=canonical.pk, source_ids=source_ids, actor=actor, strict=True)
        if not preview['can_merge']:
            blocked.append({'ids': [entry.pk for entry in entries], 'reason': ' '.join(preview['blockers'])})
            continue
        used_sources = any(model.objects.filter(spare_id__in=source_ids).exists() for model in REFERENCE_MODELS)
        if used_sources and not specific_name(canonical.name):
            blocked.append({'ids': [entry.pk for entry in entries], 'reason': 'В названии используемого дубля нет размера или составного номера. Нужна ручная сверка.'})
            continue
        candidates.append({
            'target': canonical.pk, 'sources': source_ids, 'name': canonical.name,
            'reference_counts': preview['references'], 'version': preview['version'],
        })
    return candidates, blocked


class Command(BaseCommand):
    """Требует повторного совпадения полного плана перед записью точных дублей."""

    help = 'Планирует объединение точных дублей. Для применения нужен отпечаток проверенного плана.'

    def add_arguments(self, parser):
        """Принимает автора аудита, закрытый путь отчёта и отпечаток для записи."""
        parser.add_argument('--actor-id', type=int, required=True)
        parser.add_argument('--report', type=Path, required=True)
        parser.add_argument('--apply-plan', metavar='SHA256')

    def handle(self, *args, **options):
        """Готовит отчёт и при подтверждении проводит всю партию атомарно."""
        actor = get_user_model().objects.filter(pk=options['actor_id'], is_active=True, is_superuser=True).first()
        if actor is None:
            raise CommandError('Для пакетной обработки нужен действующий суперпользователь.')
        applied = 0
        report_path = options['report']
        try:
            with report_path.open('x', encoding='utf-8') as output, transaction.atomic():
                lock_warehouse_writes('default')
                candidates, blocked = build_plan(actor)
                fingerprint = sha256(json.dumps(candidates, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if options['apply_plan']:
                    if options['apply_plan'] != fingerprint:
                        raise CommandError('План изменился. Подготовьте новый предпросмотр.')
                    for candidate in candidates:
                        preview = preview_spare_merge(
                            target_id=candidate['target'], source_ids=candidate['sources'], actor=actor, strict=True,
                        )
                        if preview['version'] != candidate['version'] or not preview['can_merge']:
                            raise CommandError('Группа изменилась после предпросмотра.')
                        audit = merge_spares(
                            confirmation=preview['confirmation'], actor=actor,
                            reason='Пакетная сверка точных названий, артикулов, категорий и складских ключей.',
                        )
                        candidate['audit_id'] = audit.pk
                        applied += len(candidate['sources'])
                summary = {
                    'fingerprint': fingerprint, 'candidate_groups': len(candidates),
                    'candidate_aliases': sum(len(row['sources']) for row in candidates), 'applied_aliases': applied,
                    'blocked_groups': len(blocked), 'blocked_reasons': dict(Counter(row['reason'] for row in blocked)),
                }
                json.dump({**summary, 'candidates': candidates, 'blocked': blocked}, output, ensure_ascii=False, indent=2)
                output.flush()
        except OSError as error:
            raise CommandError(f'Отчёт не записан: {error}') from error
        self.stdout.write(json.dumps(summary, ensure_ascii=False))
