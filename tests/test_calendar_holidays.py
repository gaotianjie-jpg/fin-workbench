"""验证正式交易日历在节假日与周末调休交界处的行为。"""

from datetime import datetime
from pathlib import Path

import pytest

from backend.catalog.rules import SHANGHAI, TradingCalendar, available_at

CALENDAR = Path(__file__).resolve().parents[1] / "backend/catalog/calendar.json"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("2023-09-28 15:01", "2023-10-09 09:15"),
        ("2024-02-09 14:59", "2024-02-19 09:15"),
        ("2025-01-27 15:01", "2025-02-05 09:15"),
        ("2026-02-13 15:01", "2026-02-24 09:15"),
    ],
)
def test_next_open_after_exchange_holiday(source, expected):
    calendar = TradingCalendar.load(CALENDAR)
    published = datetime.fromisoformat(source).replace(tzinfo=SHANGHAI)
    next_open = datetime.fromisoformat(expected).replace(tzinfo=SHANGHAI)
    assert available_at(published, calendar) == next_open
