"""Regression checks for the V10.0 load import; run from the project root."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engine.io.config import InputPaths
from engine.io.load_generate import _load_rows, inspect_cooling_load, read_intervals


class LoadCSVTests(unittest.TestCase):
    def write_csv(self, directory, body, encoding='utf-8-sig'):
        path = Path(directory) / 'load.csv'
        path.write_text(body, encoding=encoding)
        return path

    def test_uploaded_load(self):
        path = InputPaths.from_project().cooling_load_workbook
        audit = inspect_cooling_load(path)
        self.assertEqual((audit['rows'], audit['zero_load_rows']), (720, 360))
        self.assertEqual(audit['discontinuities'], [])
        segments, assumptions = read_intervals(path)
        rows = [row for segment in segments for row in segment]
        self.assertEqual(len(segments), 1)
        self.assertTrue(all(row['hours'] == 1 for row in rows))
        self.assertEqual(sum(row['load_kw'] > 0 for row in rows), 360)
        self.assertAlmostEqual(sum(row['load_kw'] for row in rows), 2177608.92)
        self.assertEqual(assumptions[0]['row'], 721)

    def test_bilingual_headers_and_gb18030(self):
        body = '月(Month),日(Day),时(Hour),冷负荷(kW)(CoolingLoad),逐时湿球温度(℃)(WetBulb)\n9,1,0,0,24.9\n9,1,1,100,25\n'
        with TemporaryDirectory() as directory:
            for encoding in ('utf-8-sig', 'gb18030'):
                rows = _load_rows(self.write_csv(directory, body, encoding))
                self.assertEqual(rows[0][0], 2)
                self.assertEqual(rows[1][2:], (100., 25., None))

    def test_timestamp_and_gap_duration(self):
        body = '时间,冷负荷,湿球温度\n2026-09-01T00:00:00,0,25\n2026-09-01T01:00:00,100,25\n2026-09-01T05:00:00,200,25\n2026-09-01T06:00:00,300,25\n'
        with TemporaryDirectory() as directory:
            segments, assumptions = read_intervals(self.write_csv(directory, body))
            self.assertEqual([len(segment) for segment in segments], [2, 2])
            self.assertEqual(assumptions[0]['unrecorded_hours'], 3.)

    def test_isolated_row_between_gaps_uses_nominal_duration(self):
        body = ('时间,冷负荷,湿球温度\n'
                '2026-09-02T12:00:00,100,25\n'
                '2026-09-02T13:00:00,100,25\n'
                '2026-09-02T14:00:00,100,25\n'
                '2026-09-02T16:00:00,100,25\n'
                '2026-09-03T09:00:00,100,25\n'
                '2026-09-03T10:00:00,100,25\n'
                '2026-09-03T11:00:00,100,25\n')
        with TemporaryDirectory() as directory:
            segments, assumptions = read_intervals(self.write_csv(directory, body))
            self.assertEqual([len(segment) for segment in segments], [3, 1, 3])
            self.assertEqual(segments[1][0]['hours'], 1.)
            self.assertEqual(assumptions[1]['basis'], 'nominal interval')
            self.assertEqual(assumptions[1]['unrecorded_hours'], 16.)

    def test_invalid_numeric_fields(self):
        with TemporaryDirectory() as directory:
            for cooling, wet in (('-1', '25'), ('nan', '25'), ('100', 'inf'), ('', '25')):
                body = f'月,日,时,冷负荷,湿球温度\n9,1,0,{cooling},{wet}\n'
                with self.assertRaisesRegex(ValueError, '第2行'):
                    _load_rows(self.write_csv(directory, body))

    def test_duplicate_time_is_rejected(self):
        body = '月,日,时,冷负荷,湿球温度\n9,1,0,0,25\n9,1,0,100,25\n'
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'Duplicate/reversed'):
                inspect_cooling_load(self.write_csv(directory, body))


if __name__ == '__main__':
    unittest.main()
