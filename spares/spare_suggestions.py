"""Ограниченные подсказки похожих названий для ручной проверки, без решения об объединении."""

from collections import defaultdict
from difflib import SequenceMatcher
import re

from .name_normalization import normalize_spare_name


STOP_WORDS = {'для', 'на', 'и', 'с', 'в', 'к', 'по', 'от', 'до', 'под'}
UNIT_WORDS = {'мм', 'см', 'м', 'км', 'кг', 'гр', 'г', 'л', 'мл', 'шт', 'mm', 'cm', 'm', 'km', 'kg', 'g', 'l', 'ml'}


def _name_parts(value):
    """Выделяет технические обозначения, размеры и единицы, которые должны совпасть буквально."""
    normalized = normalize_spare_name(value)
    tokens = re.findall(r'[^\s]+', normalized)
    codes = tuple(token for token in tokens if any(char.isdigit() for char in token))
    words = re.findall(r'[a-zа-я]+', normalized)
    units = tuple(word for word in words if word in UNIT_WORDS)
    meaningful = [word for word in words if len(word) > 2 and word not in STOP_WORDS and word not in UNIT_WORDS]
    return normalized, codes, units, meaningful


def similar_name_groups(records):
    """Сравнивает близких соседей в сортировке и предлагает только лучший вариант для каждого имени."""
    names = defaultdict(list)
    for record in records:
        normalized, codes, units, words = _name_parts(record['name'])
        if len(normalized) >= 12 and len(words) >= 2:
            names[(words[0], codes, units, len(words))].append((normalized, record))
    matches = {}
    for bucket in names.values():
        grouped = defaultdict(list)
        for normalized, record in bucket:
            grouped[normalized].append(record)
        ordered = sorted(grouped)
        best = {}
        for index, name in enumerate(ordered):
            for other in ordered[index + 1:index + 9]:
                if min(len(name), len(other)) / max(len(name), len(other)) < .9:
                    continue
                matcher = SequenceMatcher(None, name, other, autojunk=False)
                if matcher.quick_ratio() < .94:
                    continue
                score = matcher.ratio()
                if score < .94:
                    continue
                pair = (name, other)
                for key in pair:
                    if key not in best or score > best[key][0]:
                        best[key] = (score, pair)
        for score, pair in best.values():
            left, right = pair
            items = sorted(grouped[left] + grouped[right], key=lambda item: item['id'])
            matches[pair] = {'name': f'{grouped[left][0]["name"]} / {grouped[right][0]["name"]}',
                             'items': items, 'similarity': round(score * 100, 1)}
    return [matches[key] for key in sorted(matches)]
