"""Поиск действующей запчасти по её реквизитам и сохранённым алиасам."""

from re import escape

from django.db.models import Exists, OuterRef, Q

from .models import Spares


def matching_spare(query, relation=''):
    """Строит буквальный поиск без размножения строк остатков и документов."""
    prefix = f'{relation}__' if relation else ''
    pattern = escape(query)
    own_fields = Q(**{f'{prefix}name__iregex': pattern}) | Q(**{f'{prefix}sku__iregex': pattern})
    aliases = Spares.objects.filter(merged_into_id=OuterRef(f'{relation}_id' if relation else 'pk')).filter(
        Q(name__iregex=pattern) | Q(sku__iregex=pattern),
    )
    return own_fields | Q(Exists(aliases))
