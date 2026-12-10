"""历史日期核对只用分板块的第一页，允许对本地空白日期复查。"""

from datetime import date, datetime
from unittest.mock import MagicMock, Mock

import pytest

from backend.catalog.__main__ import CatalogStore
from backend.catalog.rules import SHANGHAI
from backend.catalog.source import MAX_PAGES, PLATES, CatalogSource
from backend.catalog.verify import date_range, verify_days


def test_verify_reports_short_and_excess_dates(capsys):
    days = list(date_range(date(2025, 4, 28), date(2025, 4, 30)))
    source, store = Mock(), Mock()
    source.fetch.side_effect = lambda day, page, *, plate: {
        "totalAnnouncement": {"sh": 2, "sz": 1, "bj": 0}[plate]
    }
    store.counts_by_plate.side_effect = [{"sh": 2, "sz": 1}, {}, {"sh": 3, "sz": 1}]
    assert verify_days(days, source, store) == 2
    assert [(args.args, args.kwargs) for args in source.fetch.call_args_list] == [
        ((day, 1), {"plate": plate}) for day in days for plate in PLATES
    ]
    output = capsys.readouterr().out
    assert "2025-04-29" in output and "+3" in output
    assert "补抓：make ingest-catalog START=2025-04-29 END=2025-04-29" in output
    assert "2025-04-30" in output and "-1" in output
    assert "2025-04-28" not in output
    assert "核对 3 天，其中 2 天数量不一致" in output


def test_opposite_plate_gaps_do_not_cancel(capsys):
    day = date(2025, 4, 29)
    source, store = Mock(), Mock()
    source.fetch.side_effect = lambda day, page, *, plate: {"totalAnnouncement": int(plate != "bj")}
    store.counts_by_plate.return_value = {"sh": 2}
    assert verify_days([day], source, store) == 1
    output = capsys.readouterr().out
    assert "sh 1/2" in output and "sz 1/0" in output and "补抓" in output


def test_counts_use_shanghai_date_boundaries_and_preserve_unknown_plates():
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [("sh", 20), (None, 2)]
    assert CatalogStore(conn).counts_by_plate(date(2026, 12, 7)) == {"sh": 20, None: 2}
    sql, bounds = conn.execute.call_args.args
    assert "count(DISTINCT announcement_id)" in sql
    assert "announced_at >= %s AND announced_at < %s" in sql
    assert bounds == (datetime(2026, 12, 7, tzinfo=SHANGHAI), datetime(2026, 12, 8, tzinfo=SHANGHAI))


def test_finish_day_audits_actual_persisted_union_and_checks_writes():
    day = date(2025, 4, 29)
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.__iter__.side_effect = lambda: iter([("旧编号", "sh"), ("新编号", "sh"), ("待定编号", None)])
    expected = {"sh": 3, "sz": 0, "bj": 0}
    seen = {"sh": {"新编号"}, "sz": set(), "bj": set()}
    assert CatalogStore(conn).finish_day(day, expected, seen) == {"sh": 1, "sz": 0, "bj": 0}
    assert cur.executemany.call_args.args[1] == [
        (day, "sh", 3, 2), (day, "sz", 0, 0), (day, "bj", 0, 0),
    ]
    seen["sz"].add("未写入的编号")
    with pytest.raises(RuntimeError, match="未在该板块入库"):
        CatalogStore(conn).finish_day(day, expected, seen)
    assert cur.executemany.call_count == 1


def test_source_refuses_outside_page_limit_before_http():
    source = CatalogSource()
    source.open = Mock()
    for page in (0, MAX_PAGES + 1):
        with pytest.raises(ValueError, match="页码"):
            source.fetch(date(2025, 4, 29), page, plate="sh")
    source.open.assert_not_called()
