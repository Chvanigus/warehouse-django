"""Общие проверки складских операций."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from .database_lock import lock_warehouse_writes


def require_operation_actor(actor, error_message):
    """Потребовать аутентифицированного автора с сохранённой учётной записью."""
    if not getattr(actor, 'is_authenticated', False) or actor.pk is None:
        raise ValidationError(error_message)
    from .warehouse_access import is_director
    current_actor = get_user_model()._default_manager.filter(pk=actor.pk, is_active=True).first()
    if current_actor is None:
        raise ValidationError(error_message)
    if is_director(current_actor):
        raise PermissionDenied('Директору доступен только просмотр складских данных.')


def load_operation_actor(actor, error_message):
    """Загрузить активного автора в транзакции без сохранённых в объекте прав."""
    require_operation_actor(actor, error_message)
    lock_warehouse_writes()
    current_actor = get_user_model()._default_manager.select_for_update().filter(pk=actor.pk, is_active=True).first()
    if current_actor is None:
        raise ValidationError(error_message)
    require_operation_actor(current_actor, error_message)
    return current_actor


def validate_posting_date(value):
    """Запретить проведение документа будущей датой по местному времени."""
    if value > timezone.localdate():
        raise ValidationError('Дата проведения не может быть в будущем.')
