"""Проверенное объединение справочных ссылок без перепроведения и сложения остатков."""

from collections import defaultdict
from hashlib import sha256
import json

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction

from .merge_models import SpareMergeAudit
from .database_lock import lock_warehouse_writes
from .models import Movement, Receipt, Spares, Stock, StockMinimum, StockTransfer, WriteOff
from .request_models import StockRequest
from .inventory_sheet_models import InventorySheet, InventorySheetLine
from .validators import load_operation_actor
from .warehouse_access import require_warehouse_access


MERGE_SALT = 'spares.merge.preview.v1'
MERGE_MAX_AGE = 20 * 60
MAX_MERGE_SOURCES = 20
REFERENCE_MODELS = (Stock, Receipt, WriteOff, StockTransfer, Movement, StockMinimum)


def _json_value(value):
    """Преобразует даты и точные числа в устойчивый сериализуемый снимок."""
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder, sort_keys=True, ensure_ascii=False))


def _fingerprint(value):
    """Подписывает полное состояние выбранных записей перед ручным подтверждением."""
    return sha256(json.dumps(_json_value(value), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _identifier(value):
    """Принимает только положительный целочисленный идентификатор."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValidationError('Некорректный идентификатор запчасти.')
    try:
        result = int(value)
    except (ValueError, OverflowError) as error:
        raise ValidationError('Некорректный идентификатор запчасти.') from error
    if result <= 0 or str(value).strip() != str(result) or result > 2**63 - 1:
        raise ValidationError('Некорректный идентификатор запчасти.')
    return result


def _selection(target_id, source_ids):
    """Проверяет явный выбор основной записи и ограниченного набора дублей."""
    target_id = _identifier(target_id)
    if not isinstance(source_ids, (list, tuple, set)) or not 1 <= len(source_ids) <= MAX_MERGE_SOURCES:
        raise ValidationError(f'Выберите от 1 до {MAX_MERGE_SOURCES} объединяемых записей.')
    sources = sorted(_identifier(value) for value in source_ids)
    if len(set(sources)) != len(sources) or target_id in sources:
        raise ValidationError('Основная запись и объединяемые записи должны различаться.')
    return target_id, sources


def _actor(actor):
    """Повторно проверяет действующую роль, запрет директора и отдельное право объединения."""
    lock_warehouse_writes()
    actor = load_operation_actor(actor, 'Для объединения нужен действующий сотрудник.')
    if not actor.has_perm('spares.merge_spares'):
        raise PermissionDenied('Нет права объединять запчасти.')
    return actor


def _metadata(spare):
    """Описывает исходное имя, артикул и категорию без изменения исторической записи."""
    return {
        'id': spare.pk, 'name': spare.name, 'sku': spare.sku,
        'category_id': spare.category_id, 'category_name': spare.category_name,
        'category_needs_review': spare.category_needs_review,
    }


def _mentions_request(request, spare_ids, stock_ids):
    """Находит незавершённые заявки с прямыми или косвенными ссылками на выбранные запчасти."""
    payload = request['payload']
    if not isinstance(payload, dict):
        return False

    def selected(value, ids):
        """Сравнивает сохранённый ключ без падения на повреждённом старом снимке."""
        try:
            return _identifier(value) in ids
        except ValidationError:
            return False

    kind = request['kind']
    if kind == StockRequest.Kind.RECEIPT:
        return selected(payload.get('spare'), spare_ids)
    if kind == StockRequest.Kind.RECEIPT_INVOICE:
        lines = payload.get('lines', [])
        return isinstance(lines, list) and any(
            isinstance(line, dict) and selected(line.get('spare'), spare_ids) for line in lines
        )
    field = 'spares_list' if kind == StockRequest.Kind.WRITEOFF else 'source'
    return selected(payload.get(field), stock_ids)


def _state(target_id, source_ids, actor, strict):
    """Собирает связанные записи, проверяет всю складскую область и причины запрета."""
    ids = {target_id, *source_ids}
    spares = {spare.pk: spare for spare in Spares.objects.select_for_update().filter(pk__in=ids).order_by('pk')}
    if len(spares) != len(ids):
        raise ValidationError('Одна из выбранных запчастей отсутствует. Обновите список.')
    if any(spare.merged_into_id is not None for spare in spares.values()):
        raise ValidationError('Архивная запись уже объединена. Выберите действующую основную запчасть.')
    aliases = list(Spares.objects.filter(merged_into_id__in=ids).order_by('pk').values())
    alias_ids = {alias['id'] for alias in aliases}
    references = {
        model._meta.label_lower: list(model.objects.filter(spare_id__in=ids | alias_ids).order_by('pk').values())
        for model in REFERENCE_MODELS
    }
    warehouses = set()
    for rows in references.values():
        for row in rows:
            warehouses.update(row[key] for key in ('warehouse_id', 'from_warehouse_id', 'to_warehouse_id') if key in row)
    if warehouses:
        require_warehouse_access(actor, *warehouses, write=True)
    blockers, warnings = [], []
    if any(row['spare_id'] in alias_ids for rows in references.values() for row in rows):
        blockers.append('У архивного алиаса остались складские ссылки. Нужна проверка предыдущего объединения.')
    for relation in Spares._meta.related_objects:
        if relation.related_model not in (*REFERENCE_MODELS, Spares, SpareMergeAudit):
            blockers.append('Обнаружена неподдерживаемая связь справочника. Нужна проверка администратора.')
            break

    stock_rows = references[Stock._meta.label_lower]
    stock_keys = defaultdict(list)
    for row in stock_rows:
        key = tuple(row[name] for name in Stock.key_fields if name != 'spare_id')
        stock_keys[key].append(row['id'])
    if any(len(values) > 1 for values in stock_keys.values()):
        blockers.append('Совпадут полные ключи остатков. Сложение количеств и удаление складских ID недоступны.')
    minimum_keys = defaultdict(list)
    for row in references[StockMinimum._meta.label_lower]:
        minimum_keys[(row['company_id'], row['warehouse_id'], row['measure_id'])].append(row['id'])
    if any(len(values) > 1 for values in minimum_keys.values()):
        blockers.append('Совпадут правила минимального остатка. Сначала согласуйте правила пополнения.')
    skus = {spare.sku for spare in spares.values() if spare.sku}
    skus.update(alias['sku'] for alias in aliases if alias['sku'])
    if len(skus) > 1:
        blockers.append('Разные непустые артикулы могут обозначать разные детали. Объединение запрещено.')
    measures = {
        row['measure_id'] for rows in references.values() for row in rows if 'measure_id' in row
    }
    if len(measures) > 1:
        blockers.append('Различаются единицы измерения, включая незаданную единицу. Пересчёт количества недоступен.')
    known_categories = {
        spare.category_id for spare in spares.values()
        if spare.category_id and spare.category.code != 'unknown'
    }
    if len(known_categories) > 1:
        (blockers if strict else warnings).append(
            'Категории различаются. Сохранится категория основной записи; проверьте, что это одна деталь.',
        )
    if strict:
        from .name_normalization import normalize_spare_name
        if len({normalize_spare_name(spare.name) for spare in spares.values()}) > 1:
            blockers.append('Для строгого объединения нормализованные названия должны совпадать.')
        target = spares[target_id]
        if not target.category_id or target.category.code == 'unknown':
            blockers.append('Для строгого объединения категория основной записи должна быть определена.')
        referenced_ids = {row['spare_id'] for rows in references.values() for row in rows}
        if any(
            pk in referenced_ids and (not spares[pk].category_id or spares[pk].category.code == 'unknown')
            for pk in source_ids
        ):
            blockers.append('У используемого дубля не определена категория. Требуется ручная сверка.')

    mentioned_ids = ids | {alias['id'] for alias in aliases}
    stock_ids = {row['id'] for row in stock_rows}
    pending = [
        request for request in StockRequest.objects.filter(status=StockRequest.Status.PENDING).order_by('pk').values()
        if _mentions_request(request, mentioned_ids, stock_ids)
    ]
    if pending:
        blockers.append('Есть ожидающие складские заявки на эти записи. Сначала проведите или отклоните заявки.')
    sheets = list(InventorySheetLine.objects.filter(
        count__stock_id__in=stock_ids, sheet__status=InventorySheet.Status.PENDING,
    ).order_by('pk').values())
    if sheets:
        blockers.append('Есть незавершённая инвентаризационная ведомость. Сначала завершите её проверку.')
    snapshot = {
        'spares': list(Spares.objects.filter(pk__in=ids).order_by('pk').values()),
        'aliases': aliases, 'references': references, 'pending_requests': pending, 'pending_sheets': sheets,
        'strict': strict,
    }
    return spares, aliases, references, sorted(warehouses), blockers, warnings, _fingerprint(snapshot)


def _preview(target_id, source_ids, actor, strict=False):
    """Готовит безопасный предпросмотр и короткое подписанное подтверждение снимка."""
    spares, aliases, references, warehouses, blockers, warnings, version = _state(target_id, source_ids, actor, strict)
    target = _metadata(spares[target_id])
    sources = [_metadata(spares[pk]) for pk in source_ids]
    for record in [target, *sources]:
        record['aliases'] = [alias for alias in aliases if alias['merged_into_id'] == record['id']]
    return {
        'target': target, 'sources': sources, 'can_merge': not blockers, 'blockers': blockers, 'warnings': warnings,
        'references': {str(model._meta.verbose_name_plural): len(references[model._meta.label_lower]) for model in REFERENCE_MODELS},
        'warehouse_ids': warehouses, 'version': version, 'strict': strict,
        'confirmation': signing.dumps({
            'actor': actor.pk, 'target': target_id, 'sources': source_ids, 'version': version, 'strict': strict,
        }, salt=MERGE_SALT, compress=True) if not blockers else '',
    }


@transaction.atomic
def preview_spare_merge(*, target_id, source_ids, actor, strict=False):
    """Показывает последствия только сотруднику с правом на все затронутые склады."""
    actor = _actor(actor)
    target_id, source_ids = _selection(target_id, source_ids)
    return _preview(target_id, source_ids, actor, bool(strict))


def _confirmation(confirmation, actor):
    """Проверяет срок подписи, автора и целостность явно выбранных идентификаторов."""
    try:
        payload = signing.loads(confirmation, salt=MERGE_SALT, max_age=MERGE_MAX_AGE)
        if not isinstance(payload, dict) or payload.get('actor') != actor.pk:
            raise signing.BadSignature
        target_id, source_ids = _selection(payload['target'], payload['sources'])
        version = payload['version']
        if not isinstance(version, str) or len(version) != 64 or type(payload.get('strict')) is not bool:
            raise signing.BadSignature
        return target_id, source_ids, version, payload['strict']
    except (signing.BadSignature, KeyError, TypeError, ValidationError) as error:
        raise ValidationError('Подтверждение недействительно или истекло. Откройте новый предпросмотр.') from error


@transaction.atomic
def preview_from_confirmation(*, confirmation, actor):
    """Повторно открывает только неизменившийся подписанный предпросмотр этого сотрудника."""
    actor = _actor(actor)
    target_id, source_ids, version, strict = _confirmation(confirmation, actor)
    preview = _preview(target_id, source_ids, actor, strict)
    if preview['version'] != version or not preview['can_merge']:
        raise ValidationError('Данные изменились после предпросмотра. Сначала проверьте новый предпросмотр.')
    return preview


@transaction.atomic
def merge_spares(*, confirmation, actor, reason):
    """Атомарно переносит только ссылки, архивирует дубли и сохраняет неизменяемый аудит."""
    actor = _actor(actor)
    target_id, source_ids, expected_version, strict = _confirmation(confirmation, actor)
    if not isinstance(reason, str):
        raise ValidationError('Укажите причину объединения.')
    reason = SpareMergeAudit._meta.get_field('reason').clean(reason.strip(), None)
    if not reason:
        raise ValidationError('Укажите причину объединения.')
    spares, aliases, references, warehouses, blockers, warnings, version = _state(target_id, source_ids, actor, strict)
    if expected_version != version:
        raise ValidationError('Данные изменились после предпросмотра. Сначала проверьте новый предпросмотр.')
    if blockers:
        raise ValidationError(blockers)
    reference_ids = {}
    for model in REFERENCE_MODELS:
        rows = [row for row in references[model._meta.label_lower] if row['spare_id'] in source_ids]
        reference_ids[model._meta.label_lower] = [{'id': row['id'], 'spare_id': row['spare_id']} for row in rows]
        model.objects.filter(pk__in=[row['id'] for row in rows]).update(spare_id=target_id)
    from .spare_identity import archive_spares
    archive_spares(source_ids=source_ids, target_id=target_id, using='default')
    return SpareMergeAudit.objects.create(
        target_id=target_id, actor=actor, actor_name=actor.get_username(), reason=reason,
        snapshot=_json_value({
            'target': _metadata(spares[target_id]), 'sources': [_metadata(spares[pk]) for pk in source_ids],
            'aliases_before': aliases, 'reference_ids': reference_ids, 'warehouse_ids': warehouses,
            'before_version': version, 'strict': strict, 'warnings': warnings,
            'note': 'Изменены только ссылки spare_id; количества, суммы, документы и складские ID сохранены.',
        }),
    )
