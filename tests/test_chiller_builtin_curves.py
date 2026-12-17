"""Regression coverage for the built-in water-cooled COP curves."""

from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from engine.models import chiller_coefficients as curves


class BuiltinChillerCurvesTest(TestCase):
    def test_default_curves_do_not_require_or_use_a_workbook(self):
        curves.coefficients.cache_clear()
        curves.peak_migrations.cache_clear()
        self.addCleanup(curves.coefficients.cache_clear)
        self.addCleanup(curves.peak_migrations.cache_clear)
        with patch.object(curves, "TABLE", Path("missing-default-curve.xlsx"), create=True):
            self.assertEqual(len(curves.coefficients()), 6)
            self.assertEqual(len(curves.peak_migrations()), 5)
            self.assertEqual(curves.coefficients()["其他"], (0.95, 2.5, 0.025))
            self.assertAlmostEqual(curves.peak_plr_at("水冷变频螺杆", 7, 35), 0.4593001293468933)
            self.assertAlmostEqual(curves.peak_plr_at("水冷变频螺杆", 8, 34), 0.4805080304444359)
            self.assertEqual(curves.peak_plr_at("水冷变频螺杆", 12, 38),
                             curves.peak_plr_at("水冷变频螺杆", 10, 36))
