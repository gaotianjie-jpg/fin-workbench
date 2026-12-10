import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from backend.catalog.rules import (
    SHANGHAI,
    TradingCalendar,
    announced_time,
    available_at,
    security_code,
)

CALENDAR = Path(__file__).resolve().parents[1] / "backend/catalog/calendar.json"


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.calendar = TradingCalendar.load(CALENDAR)

    def test_close_and_weekend(self):
        for before, after in [
            ("2025-03-04 14:59", "2025-03-04 15:00"),
            ("2025-03-04 15:00", "2025-03-04 15:00"),
            ("2025-03-04 15:00:00.001", "2025-03-05 09:15"),
            ("2025-03-04 15:01", "2025-03-05 09:15"),
            ("2025-03-07 23:59", "2025-03-10 09:15"),
            ("2025-03-08 10:00", "2025-03-10 09:15"),
        ]:
            with self.subTest(before=before):
                stamp = datetime.fromisoformat(before).replace(tzinfo=SHANGHAI)
                expected = datetime.fromisoformat(after).replace(tzinfo=SHANGHAI)
                self.assertEqual(available_at(stamp, self.calendar), expected)
                self.assertEqual(available_at(stamp.astimezone(UTC), self.calendar), expected)

    def test_calendar_replacement(self):
        # 仅为验证替换机制指定的虚构休市日。
        calendar = replace(self.calendar, holidays=frozenset({date(2025, 3, 10)}))
        stamp = datetime(2025, 3, 7, 16, tzinfo=SHANGHAI)
        self.assertEqual(available_at(stamp, calendar), datetime(2025, 3, 11, 9, 15, tzinfo=SHANGHAI))

    def test_unknown_publication_time_without_exchange_is_conservative(self):
        stamp = datetime(2026, 12, 7, tzinfo=SHANGHAI)
        self.assertGreater(available_at(stamp, self.calendar), stamp.replace(hour=15))
        self.assertEqual(
            available_at(stamp.astimezone(UTC), self.calendar),
            datetime(2026, 12, 8, 9, 15, tzinfo=SHANGHAI),
        )
        self.assertEqual(available_at(stamp + timedelta(milliseconds=1), self.calendar),
                         stamp.replace(hour=15))

    def test_midnight_by_exchange(self):
        # 2026-12-07 是周一，2026-12-05 是周六。
        monday = datetime(2026, 12, 7, tzinfo=SHANGHAI)
        saturday = datetime(2026, 12, 5, tzinfo=SHANGHAI)
        for exchange, day, expected in [
            ("SH", monday, "2026-12-07 09:15"), ("SZ", monday, "2026-12-07 09:15"),
            ("BJ", monday, "2026-12-08 09:15"), (None, monday, "2026-12-08 09:15"),
            ("SH", saturday, "2026-12-07 09:15"), ("BJ", saturday, "2026-12-07 09:15"),
        ]:
            with self.subTest(exchange=exchange, day=day):
                self.assertEqual(available_at(day, self.calendar, exchange),
                                 datetime.fromisoformat(expected).replace(tzinfo=SHANGHAI))
        # 有确切时刻的公告不受交易所影响。
        self.assertEqual(available_at(monday.replace(hour=10), self.calendar, "SH"),
                         monday.replace(hour=15))

    def test_calendar_bounds_include_both_publication_and_result(self):
        # 固定替换日历的末日为交易日，零点公告顺延后必须越界。
        calendar = replace(self.calendar, end=date(2026, 12, 31))
        for day in (calendar.start - timedelta(days=1), calendar.end + timedelta(days=1),
                    calendar.end):
            with self.subTest(day=day), self.assertRaisesRegex(ValueError, "日历未覆盖"):
                available_at(datetime.combine(day, time.min, SHANGHAI), calendar)

    def test_uncovered_or_naive_time(self):
        for bad in [datetime(2026, 12, 31, 16, tzinfo=SHANGHAI), datetime(2025, 3, 5, 15)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                available_at(bad, self.calendar)

    def test_preserve_milliseconds(self):
        self.assertEqual(announced_time(1), datetime(1970, 1, 1, 8, 0, 0, 1000, tzinfo=SHANGHAI))


class CodeTests(unittest.TestCase):
    def test_suffix(self):
        for code, suffix in [
            ("000000", "SZ"), ("300000", "SZ"), ("600000", "SH"),
            ("400000", "BJ"), ("800000", "BJ"), ("920000", "BJ"),
            ("900939", "SH"), ("200012", "SZ"),
        ]:
            with self.subTest(code=code):
                self.assertEqual(security_code(code), code + "." + suffix)

    def test_unrecognized_code_keeps_original_text(self):
        for code in ("910000", "210000", "500000", "700000", "100000", "1", "Ａ０００００"):
            with self.subTest(code=code):
                self.assertEqual(security_code(code), code)
