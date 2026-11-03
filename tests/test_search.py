"""Real SQLite searches: Russian names, compound queries and existing filters."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import config
import storage
from backend import carsdb


class CatalogSearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='encar-search-')
        self.patches = [patch.object(config, 'DB_BACKEND', 'sqlite'),
                        patch.object(config, 'DB_PATH', str(Path(self.tmp.name) / 'cars.db')),
                        patch.object(carsdb, 'PH', '?')]
        for item in self.patches:
            item.start()
        storage.init()
        storage.upsert_cars([
            {'id': 1, 'make': '기아', 'manufacturer_en': 'Kia', 'model': '스포티지 5세대', 'model_group_en': 'Sportage', 'year': 2022},
            {'id': 2, 'make': '포르쉐', 'manufacturer_en': 'Porsche', 'model': '카이엔', 'model_group_en': 'Cayenne', 'year': 2021},
            {'id': 3, 'make': '현대', 'manufacturer_en': 'Hyundai', 'model': '아반떼', 'model_group_en': 'Avante', 'year': 2018},
            {'id': 4, 'make': '기아', 'manufacturer_en': 'Kia', 'model': '쏘렌토', 'model_group_en': 'Sorento', 'year': 2023},
            {'id': 5, 'make': 'BMW', 'manufacturer_en': 'BMW', 'model': 'X5 (G05)', 'model_group_en': 'X5', 'year': 2020},
        ])

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def ids(self, text, **filters):
        total, rows = carsdb.query_cars({'q': text, **filters})
        self.assertEqual(total, len(rows))
        return {row['id'] for row in rows}

    def test_russian_brand_and_model_names_match_inventory_languages(self):
        for query in ('киа', 'КИЯ', 'Kia', '기아'):
            self.assertEqual(self.ids(query), {1, 4}, query)
        for query in ('Кайен', 'кайенн', 'cayenne', '카이엔'):
            self.assertEqual(self.ids(query), {2}, query)
        for query in ('ХЁНДАЙ', 'хендай', 'Hyundai'):
            self.assertEqual(self.ids(query), {3}, query)

    def test_brand_model_and_numeric_filters_are_combined(self):
        self.assertEqual(self.ids('КИА спортейдж'), {1})
        self.assertEqual(self.ids('Порше Cayenne'), {2})
        self.assertEqual(self.ids('Киа', year_min=2023), {4})
        self.assertEqual(self.ids('Киа', make='포르쉐'), set())
        self.assertEqual(self.ids('Порше спортейдж'), set())

    def test_prefixes_model_codes_and_empty_results(self):
        self.assertEqual(self.ids('кай'), {2})
        self.assertEqual(self.ids('БМВ х5'), {5})
        self.assertEqual(self.ids('автомобилькоторогонет'), set())

    def test_punctuation_cannot_turn_into_a_wildcard_or_sql(self):
        for query in ('%', '_', "' OR 1=1 --"):
            self.assertEqual(self.ids(query), set())
        self.assertEqual(self.ids('  КИА   Спортейдж  '), {1})


if __name__ == '__main__':
    unittest.main()
