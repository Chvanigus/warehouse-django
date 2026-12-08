"""Консервативное сравнение названий без изменения размеров, артикулов и пунктуации."""

import hashlib
import unicodedata


def normalize_spare_name(value):
    """Свести Юникод, регистр, ё/е и пробелы, сохранив технические различия имени."""
    value = unicodedata.normalize('NFKC', str(value or '')).casefold().replace('ё', 'е')
    return ' '.join(value.split())


def spare_name_key(value):
    """Вернуть ограниченный по длине ключ точного нормализованного названия."""
    return hashlib.sha256(normalize_spare_name(value).encode('utf-8')).hexdigest()
