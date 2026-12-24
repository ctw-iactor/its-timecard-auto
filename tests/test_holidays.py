"""Holiday handling: punch.py skips national holidays, and the DGPA CSV converter works."""

import os
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "holidays"))

import punch  # noqa: E402
import dgpa_csv_to_holidays as conv  # noqa: E402
from test_punch import FakeSiteTestCase, at  # noqa: E402


class HolidayPunchTests(FakeSiteTestCase):
    def test_holiday_is_skipped_without_login(self):
        c = self.client()
        holidays = frozenset({date(2026, 12, 25)})
        code = punch.run_punch(c, "in", clock=lambda: at(9, 1, day=25),
                               sleep=lambda s: None, holidays=holidays)
        self.assertEqual(code, punch.EXIT_OK)
        self.assertEqual(self.site.sessions, set())  # never logged in
        self.assertEqual(self.site.punch_calls, [])

    def test_holiday_out_is_skipped_too(self):
        c = self.client()
        holidays = frozenset({date(2026, 12, 25)})
        code = punch.run_punch(c, "out", clock=lambda: at(18, 25, day=25),
                               sleep=lambda s: None, holidays=holidays)
        self.assertEqual(code, punch.EXIT_OK)
        self.assertEqual(self.site.punch_calls, [])

    def test_normal_day_still_punches(self):
        c = self.client()
        holidays = frozenset({date(2026, 12, 25)})
        code = punch.run_punch(c, "in", clock=lambda: at(9, 1, day=28),
                               sleep=lambda s: None, holidays=holidays)
        self.assertEqual(code, punch.EXIT_OK)
        self.assertEqual(len(self.site.punch_calls), 1)


class LoadHolidaysTests(unittest.TestCase):
    def _write(self, text):
        fd, path = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        self.addCleanup(os.remove, path)
        return path

    def test_parses_dates_and_ignores_comments(self):
        path = self._write("# header\n2026-12-25  # 行憲紀念日\n\n2026-01-01\n")
        self.assertEqual(punch.load_holidays(path), frozenset({date(2026, 12, 25), date(2026, 1, 1)}))

    def test_invalid_line_is_ignored(self):
        path = self._write("2026-13-40\n2026-05-01\n")
        self.assertEqual(punch.load_holidays(path), frozenset({date(2026, 5, 1)}))

    def test_missing_file_means_no_holidays(self):
        self.assertEqual(punch.load_holidays("/nonexistent/holidays.txt"), frozenset())

    def test_unset_path_means_no_holidays(self):
        self.assertEqual(punch.load_holidays(None), frozenset())


class DgpaCsvTests(unittest.TestCase):
    SAMPLE = (
        "西元日期,星期,是否放假,備註,名稱\n"
        "20270101,五,2,,開國紀念日\n"
        "20270102,六,0,,\n"
        "2027/2/4,四,2,,小年夜\n"
    )

    def test_only_holiday_rows_are_written(self):
        self.assertEqual(
            conv.convert(self.SAMPLE),
            ["2027-01-01  # 開國紀念日", "2027-02-04  # 小年夜"],
        )

    def test_big5_file_is_accepted(self):
        raw = self.SAMPLE.encode("cp950")
        self.assertEqual(len(conv.convert(conv._decode(raw))), 2)

    def test_missing_flag_column_is_an_error(self):
        with self.assertRaises(ValueError):
            conv.convert("西元日期,星期\n20270101,五\n")


if __name__ == "__main__":
    unittest.main()
