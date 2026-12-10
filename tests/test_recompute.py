"""以分批游标替身核对重算输入、更新范围和事务失败边界。"""

from datetime import datetime
from unittest.mock import MagicMock

import pytest

from backend.catalog.recompute import recompute
from backend.catalog.rules import SHANGHAI, TradingCalendar


def test_recompute_updates_only_changed_rows():
    conn = MagicMock()
    source = conn.cursor.return_value.__enter__.return_value
    midnight = datetime(2026, 12, 7, tzinfo=SHANGHAI)
    old_close = midnight.replace(hour=15)
    millis = int(midnight.timestamp()) * 1000
    source.fetchmany.side_effect = [[("示例甲", millis, old_close, "BJ")],
                                   [("示例乙", millis + 1, old_close, "BJ")],
                                   [("示例丙", millis, old_close, "SH")], []]
    conn.execute.return_value.rowcount = 1

    assert recompute(conn, TradingCalendar.load()) == (3, 2)
    updates = [call.args[1] for call in conn.execute.call_args_list[1:]]
    # 北交所零点顺延到下一交易日，沪市零点记当日开盘前。
    assert updates == [(["示例甲"], [datetime(2026, 12, 8, 9, 15, tzinfo=SHANGHAI)]),
                       (["示例丙"], [datetime(2026, 12, 7, 9, 15, tzinfo=SHANGHAI)])]


def test_recompute_aborts_whole_transaction_for_uncovered_date():
    conn = MagicMock()
    source = conn.cursor.return_value.__enter__.return_value
    calendar = TradingCalendar.load()
    invalid = datetime(calendar.start.year - 1, 12, 1, tzinfo=SHANGHAI)
    source.fetchmany.side_effect = [[("示例", int(invalid.timestamp()) * 1000, invalid, "SH")]]
    with pytest.raises(ValueError, match="公告 示例.*日历未覆盖"):
        recompute(conn, calendar)
    assert conn.transaction.return_value.__exit__.call_args.args[0] is ValueError
