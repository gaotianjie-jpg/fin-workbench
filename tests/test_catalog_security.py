"""未知证券代码应保留来源值并能随整页公告入库。"""

import pytest

from backend.catalog.ingest import catalog_row
from backend.catalog.rules import TradingCalendar


@pytest.mark.parametrize(
    ("source_code", "expected", "exchange"),
    [
        ("910001", "910001", None),
        ("样例代码", "样例代码", None),
        ("900001", "900001.SH", "SH"),
        ("200001", "200001.SZ", "SZ"),
    ],
)
def test_catalog_preserves_security_code(source_code, expected, exchange):
    item = {
        "announcementId": "示例公告", "secCode": source_code, "secName": "示例科技",
        "announcementTitle": "示例标题", "announcementTime": 1741060800123,
        "adjunctUrl": "archive/example.pdf",
    }
    row = catalog_row(item, TradingCalendar.load())
    assert row["security_code"] == expected
    assert row["exchange"] == exchange
