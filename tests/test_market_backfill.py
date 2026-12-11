"""虚构证券验证后复权、切换行业、丢页、交易时钟与断点。"""

import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock, patch

import psycopg
import pytest
import requests
from psycopg.rows import dict_row

from backend.catalog.rules import SHANGHAI, TradingCalendar
from backend.common import db
from backend.market.__main__ import (
    daily_index_levels,
    last_close,
    retry,
    stock_data,
    write_stock_cache,
)
from backend.market.api import prices_as_of
from backend.market.service import changes, join_prices, save
from backend.market.throttle import limited_http

MON = date(2025, 11, 3)
TUE = MON + timedelta(days=1)
WED = TUE + timedelta(days=1)
FICTION = "699993.SH"
BANK = "801780"
TECH = "801750"


def samples():
    prices = [{"date": day, "close": "12.32", "amount": "1000.02"} for day in (MON, TUE, WED)]
    factors = [{"date": MON, "hfq_factor": "1"}, {"date": TUE, "hfq_factor": "1.5"}]
    rows = [{"symbol": "699993", "start_date": day, "industry_code": code}
            for day, code in [(TUE, "710101"), (MON, "480101")]]
    return prices, factors, changes(rows)[FICTION]


def test_price_and_industry_switch_on_effective_day():
    prices, factors, h = samples()
    indexes = {BANK: {MON: 123}, TECH: {TUE: 231, WED: 232}}
    rows, missing = join_prices(prices, factors, h, indexes.get, [MON, TUE, WED], FICTION)
    assert missing == []
    assert [r[2:] for r in rows] == [
        (Decimal("12.32"), Decimal("1000.02"), BANK, 123),
        (Decimal("18.48"), Decimal("1000.02"), TECH, 231),
        (Decimal("18.48"), Decimal("1000.02"), TECH, 232),
    ]


def test_missing_index_untraded_and_future_factor_are_never_filled_forward():
    prices, factors, h = samples()
    rows, missing = join_prices(prices[:2], factors[1:], h, lambda _: {}, [MON, TUE, WED], FICTION)
    assert rows == []
    assert [day for day, _ in missing] == [MON, TUE, WED]
    assert len({why for _, why in missing}) == 3


def test_invalid_or_duplicate_prices_fail_instead_of_marking_complete():
    prices, factors, h = samples()
    with pytest.raises(ValueError, match="重复"):
        join_prices(prices * 2, factors, h, lambda _: {}, [MON, TUE, WED], FICTION)
    prices[0]["amount"] = "NaN"
    with pytest.raises(ValueError, match="无效数字"):
        join_prices(prices, factors, h, lambda _: {MON: 100}, [MON], FICTION)


def test_daily_uses_last_closed_session_and_range_cannot_include_future():
    calendar = TradingCalendar.load()
    assert last_close(calendar, datetime(2025, 11, 3, 16, 29, tzinfo=SHANGHAI)) == date(2025, 10, 31)
    assert last_close(calendar, datetime(2025, 11, 3, 16, 30, tzinfo=SHANGHAI)) == MON


def test_retry_recovers_timeout_without_retrying_an_invalid_result():
    fetch = Mock(side_effect=[requests.Timeout(), 23])
    with patch("backend.market.__main__.time.sleep") as sleep:
        assert retry(fetch) == 23
        sleep.assert_called_once_with(2)
    with pytest.raises(ValueError):
        retry(Mock(side_effect=ValueError()))
    response = requests.Response()
    response.status_code = 429
    limited = Mock(side_effect=requests.HTTPError(response=response))
    with pytest.raises(requests.HTTPError):
        retry(limited)
    limited.assert_called_once()


def test_http_limit_covers_each_transport_request(tmp_path):
    from requests.adapters import HTTPAdapter

    adapter = HTTPAdapter()
    request = requests.Request("GET", "https://www.swsresearch.com/test").prepare()
    with patch.object(HTTPAdapter, "send", return_value=Mock()), patch(
        "backend.market.throttle.time.time", return_value=1000
    ), patch("backend.market.throttle.time.sleep") as sleep:
        with limited_http(tmp_path / "clock") as counts:
            adapter.send(request)
        with limited_http(tmp_path / "clock"):
            adapter.send(request)
        assert counts["requests"] == 1
        assert sleep.call_args.args[0] == pytest.approx(1.05)


def test_daily_index_fallback_requires_the_exact_day():
    same_day = [{"指数代码": BANK, "发布日期": MON, "收盘指数": "123.01"}]
    assert daily_index_levels(same_day, MON) == {BANK: Decimal("123.01")}
    with pytest.raises(ValueError, match="日期或代码异常"):
        daily_index_levels(same_day, TUE)


def test_unresolved_index_reuses_prices_without_a_second_stock_request(tmp_path):
    cache = tmp_path / "stock.json.gz"
    data = {"refresh": False, "observed": str(MON), "prices": [], "factors": []}
    write_stock_cache(cache, data)
    with patch("backend.market.__main__.retry", side_effect=AssertionError("不应联网")):
        assert stock_data(cache, FICTION, MON, TUE, str(WED)) == data


def test_database_partial_resume_idempotence_and_close_cutoff():
    url = os.environ.get("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("未提供工作流测试库连接串")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        try:
            conn.execute("SET LOCAL ROLE fw_app")
            prices, factors, h = samples()
            rows, _ = join_prices(prices, factors, h, lambda _: {MON: 123, TUE: 231},
                                  [MON, TUE], FICTION)
            assert save(conn, FICTION, MON, TUE, rows[:1], False) == 1
            assert conn.execute("SELECT count(*) n FROM market_backfill_done WHERE security_code=%s",
                                (FICTION,)).fetchone()["n"] == 0
            assert save(conn, FICTION, MON, TUE, rows, True) == 1
            assert save(conn, FICTION, MON, TUE, rows, True) == 0
            assert conn.execute("SELECT row_count FROM market_backfill_done WHERE security_code=%s",
                                (FICTION,)).fetchone()["row_count"] == 2
            db.apply_context(conn, as_of=datetime(2025, 11, 4, 16, 29, 59, tzinfo=SHANGHAI))
            assert [r["trade_date"] for r in prices_as_of(conn, FICTION, MON, TUE)] == [MON]
            db.apply_context(conn, as_of=datetime(2025, 11, 4, 16, 30, tzinfo=SHANGHAI))
            assert [r["trade_date"] for r in prices_as_of(conn, FICTION, MON, TUE)] == [MON, TUE]
            with pytest.raises(ValueError, match="与库内记录不同"):
                save(conn, FICTION, MON, TUE, [(*rows[0][:-1], 9999)], True)
        finally:
            conn.rollback()
