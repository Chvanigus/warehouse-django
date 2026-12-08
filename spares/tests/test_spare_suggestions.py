"""Проверки консервативных подсказок имён с сохранением технических различий."""

from django.test import SimpleTestCase

from spares.spare_suggestions import similar_name_groups


class SpareSuggestionTests(SimpleTestCase):
    """Проверяет подсказки для ручной сверки без отождествления размеров, кодов и артикулов."""

    def groups(self, *names):
        """Готовит независимые строки без базы для сравнения названий."""
        return similar_name_groups([{'id': index + 1, 'name': name, 'sku': f'SKU-{index}'}
                                    for index, name in enumerate(names)])

    def test_suggests_close_name_typo_independently_of_sku(self):
        """Показывает опечатку как подсказку, не используя сходство разных артикулов."""
        groups = self.groups('Подшипник роликовый усиленный', 'Подшипник роликовыи усиленный')
        self.assertEqual(len(groups), 1)
        self.assertGreaterEqual(groups[0]['similarity'], 94)
        self.assertEqual(len(groups[0]['items']), 2)

    def test_numbers_codes_units_and_dimensions_must_match(self):
        """Не предлагает технически разные детали даже при почти одинаковом длинном названии."""
        for names in (
            ('Подшипник роликовый 6205', 'Подшипник роликовыи 6206'),
            ('Фильтр масляный двигателя LF123', 'Фильтр масляный двигателя OF123'),
            ('Подшипник роликовый 10 мм', 'Подшипник роликовыи 10 см'),
            ('Подшипник роликовый 10х20', 'Подшипник роликовыи 10х21'),
            ('Подшипник роликовый 10.0', 'Подшипник роликовыи 10,0'),
        ):
            with self.subTest(names=names):
                self.assertEqual(self.groups(*names), [])

    def test_excludes_exact_normalized_and_short_names(self):
        """Не повторяет точные группы и не строит подсказки для одиночных коротких слов."""
        self.assertEqual(self.groups('Ёмкость складская', '  ЕМКОСТЬ  СКЛАДСКАЯ '), [])
        self.assertEqual(self.groups('Фильтр', 'Филтр'), [])

    def test_group_order_is_stable_when_input_order_changes(self):
        """Сохраняет одинаковую выдачу при другом порядке чтения справочника."""
        records = [{'id': 1, 'name': 'Подшипник роликовый усиленный', 'sku': None},
                   {'id': 2, 'name': 'Подшипник роликовыи усиленный', 'sku': None}]
        self.assertEqual(similar_name_groups(records), similar_name_groups(list(reversed(records))))
