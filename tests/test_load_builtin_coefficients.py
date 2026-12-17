"""Regression for load generation with only the weather database."""

from datetime import date
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.services import load_service


class BuiltinLoadCoefficientsTest(TestCase):
    def test_catalog_and_generation_do_not_require_a_coefficients_workbook(self):
        generator = load_service._generator()
        database = generator.find_input(generator.DB_NAME)
        with patch.object(generator, "find_input",
                          side_effect=lambda name: database if name == generator.DB_NAME else None):
            catalog = load_service.catalog()
            self.assertEqual(len(catalog["buildings"]), 10)
            self.assertIn("展览会场", catalog["buildings"])
            day = date(catalog["year"], 7, 24)
            with TemporaryDirectory() as folder:
                target, _, stats, _ = load_service.generate(
                    folder, province="广西", city="南宁", building="展览会场",
                    indoor_t=26, indoor_rh=50, peak_kw=1000,
                    start_date=day, end_date=day, operating_start=8, operating_end=18,
                )
                self.assertTrue(target.is_file())
                self.assertEqual(stats["rows"], 24)
