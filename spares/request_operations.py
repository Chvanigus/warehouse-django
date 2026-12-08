"""Преобразование заявок на складские документы в проведённые операции."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Model

from .forms import OperationReceiptForm, OperationWriteOffForm
from .invoice_forms import InvoiceHeaderForm, InvoiceLineForm
from .invoice_services import post_receipt_invoice
from .transfer_forms import TransferForm
from .transfer_models import post_transfer
from .validators import load_operation_actor
from .warehouse_access import require_warehouse_access, scope_form


def extract_payload_warehouse_ids(kind, payload):
    """Извлекает полный набор существующих складов; некорректный снимок не получает область доступа."""
    from .models import Stock, Warehouses

    def identifier(value):
        """Принимает только положительный целочисленный ключ JSON или HTML-формы."""
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError
        result = int(value)
        if result <= 0 or str(value).strip() != str(result):
            raise ValueError
        return result

    try:
        if not isinstance(payload, dict):
            return set()
        if kind == 'receipt':
            ids = {identifier(payload['warehouse'])}
        elif kind == 'receipt_invoice':
            ids = {identifier(payload['header']['warehouse'])}
        elif kind == 'writeoff':
            ids = {Stock.objects.get(pk=identifier(payload['spares_list'])).warehouse_id}
        elif kind == 'transfer':
            ids = {
                Stock.objects.get(pk=identifier(payload['source'])).warehouse_id,
                identifier(payload['destination']),
            }
        else:
            return set()
        return ids if Warehouses.objects.filter(pk__in=ids).count() == len(ids) else set()
    except (KeyError, TypeError, ValueError, OverflowError, Stock.DoesNotExist):
        return set()


def validate_payload_spares_active(kind, payload):
    """Отклоняет устаревшие формы с архивными справочными ID вместо скрытой замены детали."""
    from .models import Spares
    if not isinstance(payload, dict):
        return
    if kind == 'receipt':
        values = [payload.get('spare')]
    elif kind == 'receipt_invoice':
        lines = payload.get('lines', [])
        values = [line.get('spare') for line in lines if isinstance(line, dict)] if isinstance(lines, list) else []
    else:
        return
    ids = set()
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            continue
        try:
            identifier = int(value)
        except (ValueError, OverflowError):
            continue
        if 0 < identifier <= 2**63 - 1:
            ids.add(identifier)
    if Spares.objects.filter(pk__in=ids, merged_into__isnull=False).exists():
        raise ValidationError('Запчасть уже объединена. Обновите форму и выберите действующую основную запись.')


def _serialize_value(value):
    """Преобразует модель, дату или точное число для хранения в JSON."""
    if isinstance(value, Model):
        return value.pk
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def serialize_form_data(data):
    """Сохраняет идентификаторы и введённые значения вместо объектов формы."""
    return {name: _serialize_value(value) for name, value in data.items()}


def assignment_snapshot(assignment):
    """Фиксирует выбранного работника и технику до согласования списания."""
    return {'worker': assignment.worker_id, 'machine': assignment.machine_id, 'trailer': assignment.trailer_id}


def _validate_form(form):
    """Проверяет актуальные справочники и ограничения перед записью."""
    if form.is_valid():
        return form
    errors = form.errors.get_json_data()
    raise ValidationError([
        f'{form.fields[field].label} — {item["message"]}' if field in form.fields else item['message']
        for field, items in errors.items() for item in items
    ])


def _journal_result(route, entry):
    """Возвращает адрес точной записи в журнале простых операций."""
    return {'route': route, 'pk': entry.pk, 'query': {'entry': entry.pk}}


def _apply_receipt(payload, actor):
    """Проверяет сохранённые реквизиты и проводит приход одной позиции."""
    receipt = _validate_form(scope_form(OperationReceiptForm(payload), actor)).save()
    return _journal_result('operations:receipts', receipt)


def _apply_invoice(payload, actor):
    """Повторно проверяет реквизиты и проводит все позиции накладной."""
    header = _validate_form(scope_form(InvoiceHeaderForm(payload['header']), actor)).cleaned_data
    lines = [_validate_form(scope_form(InvoiceLineForm(line), actor)).cleaned_data for line in payload['lines']]
    invoice = post_receipt_invoice(
        actor=actor, header=header, lines=lines, preview_version=payload.get('preview_version'),
    )
    return {'route': 'invoices:detail', 'pk': invoice.pk}


def _apply_writeoff(payload, actor):
    """Проверяет остаток и неизменность назначения перед списанием."""
    form = _validate_form(scope_form(OperationWriteOffForm(payload), actor))
    if assignment_snapshot(form.cleaned_data['machine_list']) != payload['assignment']:
        raise ValidationError('Назначение техники изменилось после подачи заявки. Оформите новую заявку.')
    return _journal_result('operations:writeoffs', form.save())


def _apply_transfer(payload, actor):
    """Повторно проверяет склады и количество перед проведением перемещения."""
    transfer = post_transfer(actor=actor, **_validate_form(scope_form(TransferForm(payload), actor)).cleaned_data)
    return {'route': 'transfers:detail', 'pk': transfer.pk}


OPERATIONS = {
    'receipt': _apply_receipt,
    'receipt_invoice': _apply_invoice,
    'writeoff': _apply_writeoff,
    'transfer': _apply_transfer,
}


@transaction.atomic
def apply_request(kind, payload, actor):
    """Проводит одну заявку от имени согласовавшего сотрудника и возвращает ссылку."""
    operation = OPERATIONS.get(kind)
    if operation is None:
        raise ValidationError('Неизвестный вид складской заявки.')
    actor = load_operation_actor(actor, 'Для проведения заявки нужен действующий автор.')
    require_warehouse_access(actor, *extract_payload_warehouse_ids(kind, payload), write=True)
    validate_payload_spares_active(kind, payload)
    try:
        return operation(payload, actor)
    except (IntegrityError, KeyError, TypeError, ValueError) as error:
        raise ValidationError('Реквизиты заявки изменились или недоступны. Проверьте заявку и справочники.') from error
