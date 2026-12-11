"""独立开发库回滚演练：应用只增，建表账号私改，结算、行情复算和实时三路调权。"""

import os
from bisect import bisect_left
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.catalog.rules import SHANGHAI
from backend.common import db
from backend.predict import live, model, weights
from backend.predict.market import Market, trading_days


@pytest.fixture
def conn():
    dsn = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("需要专用测试库 WORKBENCH_TEST_DATABASE_URL")
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        c.execute("SET LOCAL ROLE fw_app")
        try:
            yield c
        finally:
            c.rollback()


def event(conn, at, title="虚构公司股份回购预案"):
    key = uuid4().hex
    code = f"9{int(key[:8], 16) % 100000:05d}.SH"
    conn.execute(
        """
        INSERT INTO raw_announcements
            (announcement_id, security_code, security_name, exchange, title, topic, official_url,
             announced_at, announcement_time_ms, available_at)
        VALUES (%s,%s,'虚构公司','SH',%s,'share_buyback','https://example.invalid',%s,%s,%s)
    """,
        (key, code, title, at, int(at.timestamp() * 1000), at),
    )
    eid = conn.execute(
        """
        INSERT INTO pit_buyback_events(announcement_id,security_code,prompt_version,model,evidence)
        VALUES (%s,%s,'ref','虚构','{}') RETURNING id
    """,
        (key, code),
    ).fetchone()["id"]
    return key, code, eid


def bar(conn, code, day, price, industry=100):
    conn.execute("RESET ROLE")
    conn.execute(
        """
        INSERT INTO pit_daily_market(security_code,trade_date,adjusted_close,turnover,
                                     sw_level1_industry,industry_index_level)
        VALUES (%s,%s,%s,1000,%s,%s)
    """,
        (code, day, price, "演练行业" + code, industry),
    )
    conn.execute("SET LOCAL ROLE fw_app")


def old_signal(conn, horizon=20):
    days = trading_days()
    # 在结算窗口之前，旧预测已登记；另构造一条很接近 0.5 的概率核对高精度误差。
    end = bisect_left(days, datetime.now(SHANGHAI).date()) - 3
    pos = end - horizon
    at = datetime.combine(days[pos], time(9, 15), SHANGHAI)
    key, code, eid = event(conn, at)
    row = conn.execute(
        """
        INSERT INTO prediction_signal_ledger (event_id,registered_at,target,horizon_days,probability,model_version)
        VALUES (%s,%s,%s,%s,.60000000000000001,'测试模型') RETURNING id
    """,
        (eid, at + timedelta(seconds=1), live.TARGET, horizon),
    ).fetchone()["id"]
    bar(conn, code, days[pos - 1], 101)
    bar(conn, code, days[pos], 100)
    bar(conn, code, days[end], 110, 101)
    conn.execute(
        """
        INSERT INTO predict_live_inputs
            (ledger_id,announcement_id,security_code,available_at,entry_date,industry,base_probability,
             llm_probability,weights)
        VALUES (%s,%s,%s,%s,%s,%s,.4,1,'{"lr":0.34,"llm":0.33,"base":0.33}')
    """,
        (row, key, code, at, days[pos], "演练行业" + code),
    )
    return row, code, days[end], at


def test_real_settlement_recheck_snapshot_and_weekly_weights(conn):
    row, code, end, at = old_signal(conn)
    before = weights.view(conn)
    # 未到期或仅有登记均不参与实时算例。
    assert before["source"] != "live" or before["sample_size"] == 0
    result = live.settle(conn)
    assert result["settled"] >= 1
    assert result["verification"]["ok"]
    assert result["recheck"]["mismatches"] == []
    assert live.settle(conn)["settled"] == 0
    scores = live.dashboard(conn)["scores"]
    scored = next(s for s in scores if s["horizon"] == 20)
    assert scored["n"] and scored["base"]["brier"] > scored["model"]["brier"]
    assert conn.execute(
        "SELECT count(*) AS n FROM effect_metrics WHERE metric='实时20日逻辑回归校准偏差'"
    ).fetchone()["n"]
    result = weights.update(conn)
    assert result["source"] == "live" and result["sample_size"] >= 1
    assert result["routes"][1]["new"] > result["routes"][2]["new"]
    assert weights.update(conn)["saved_id"] == result["saved_id"]
    db.apply_context(conn, as_of=at + timedelta(minutes=5))
    assert live.dashboard(conn)["settled"] == 0
    assert not live.recheck(conn)["mismatches"]
    with pytest.raises(ValueError, match="切回"):
        weights.update(conn)
    db.apply_context(conn)
    conn.execute("RESET ROLE")
    conn.execute(
        "UPDATE pit_daily_market SET adjusted_close=50 WHERE security_code=%s AND trade_date=%s",
        (code, end),
    )
    conn.execute("SET LOCAL ROLE fw_app")
    assert row in {r["ledger_id"] for r in live.recheck(conn)["mismatches"]}


def test_drill_and_owner_change_live_row_rollback(conn):
    row, _, _, _ = old_signal(conn)
    old_signal(conn, 5)
    original = live.verify(conn)
    assert original["ok"]
    exercise = live.drill(conn)
    assert exercise["source"] == "live" and exercise["detected"]
    assert exercise["tampered_row"] == exercise["first_broken"] and exercise["rate"] == 1
    assert live.verify(conn) == original
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        conn.execute("UPDATE prediction_signal_ledger SET probability=0 WHERE id=%s", (row,))
    # 开发库中同一事务模拟建表账号维护；回滚恢复数据和触发器。
    conn.execute("SAVEPOINT owner_drill")
    conn.execute("RESET ROLE")
    conn.execute("ALTER TABLE prediction_signal_ledger DISABLE TRIGGER immutable_history")
    conn.execute("UPDATE prediction_signal_ledger SET probability=0.9 WHERE id=%s", (row,))
    conn.execute("ALTER TABLE prediction_signal_ledger ENABLE TRIGGER immutable_history")
    conn.execute("SET LOCAL ROLE fw_app")
    broken = live.verify(conn)
    assert not broken["ok"] and broken["first_broken"] == row and broken["affected"] >= 2
    conn.execute("ROLLBACK TO SAVEPOINT owner_drill")
    assert live.verify(conn) == original


def test_register_window_and_three_horizons(conn):
    from backend.predict import memory

    now = datetime.now(SHANGHAI)
    days = trading_days()
    at = datetime.combine(Market.entry_date(now), time(15), SHANGHAI)
    # 最近一次交易日收盘对应「下一收盘前」的有效事件。
    pos = bisect_left(days, at.date()) - 1
    at = datetime.combine(days[pos], time(15), SHANGHAI)
    _, code, eid = event(conn, at)
    bar(conn, code, days[pos - 1], 100)
    forecasts = {
        h: {"probability": 0.6, "base_probability": 0.5, "model_version": "测试"}
        for h in live.HORIZONS
    }
    with (
        patch.object(model, "live_probabilities", return_value=forecasts),
        patch.object(memory, "live_judgment", return_value=1),
    ):
        result = live.register(conn)
        assert result["registered"] >= 3
        assert live.register(conn)["registered"] == 0
    rows = conn.execute(
        """
        SELECT l.horizon_days,l.registered_at,i.llm_probability FROM prediction_signal_ledger l
        JOIN predict_live_inputs i ON i.ledger_id=l.id WHERE l.event_id=%s ORDER BY l.horizon_days
    """,
        (eid,),
    ).fetchall()
    assert [r["horizon_days"] for r in rows] == [1, 5, 20]
    assert all(
        at < r["registered_at"] < datetime.combine(Market.entry_date(at), time(15), SHANGHAI)
        for r in rows
    )
    assert [r["llm_probability"] for r in rows] == [None, None, Decimal(1)]


def test_weight_caps_normalize_and_compare_same_set():
    rows = weights.allocation(
        {"lr": 0.6, "llm": 0.32, "base": 0.08}, {"lr": 1, "llm": 0, "base": 0}
    )
    assert sum(r["new"] for r in rows) == pytest.approx(1)
    assert all(0.05 <= r["new"] <= 0.85 and abs(r["change"]) <= 0.1000001 for r in rows)
    assert rows[0]["change"] == pytest.approx(-0.1)
    day = trading_days()[200]
    future = {"day": day + timedelta(days=1), "lr": 0, "base": 0, "llm": 0, "outcome": 1}
    assert weights.calculate([future], 20, "live", weights.INITIAL, day)["routes"] == []


def test_setup_loads_clean_replay_and_reloads_without_fabricating_results(conn):
    # 模拟真实批次的接口，事务回滚。虚构数据不能通过默认生产回放靶子进入演练表。
    at = datetime(2024, 1, 3, 9, 15, tzinfo=SHANGHAI)
    for pool, key in (("demo", "demo06-only"), ("first_plan", "rollback-only")):
        run = conn.execute(
            """
            INSERT INTO predict_runs(kind,config) VALUES ('replay',jsonb_build_object('pool',%s::text))
            RETURNING id
        """,
            (pool,),
        ).fetchone()["id"]
        conn.execute(
            """
            INSERT INTO predict_replay_predictions
                (run_id,announcement_id,security_code,available_at,entry_date,horizon_days,segment,
                 probability,base_probability,outcome,stock_return,industry_return)
            VALUES (%s,%s,'999999.SH',%s,%s,20,'tune',.6,.5,1,.2,.1)
        """,
            (run, key, at, at.date()),
        )
    count = live.drill_counts(conn, "replay")["attempts"]
    assert live.setup_drill(conn)["source"] == "replay"
    result = live.drill(conn)
    assert result["source"] == "replay" and result["first_broken"] == 1
    for _ in range(2):
        assert live.setup_drill(conn)["ok"]
    assert live.drill_counts(conn, "replay")["attempts"] == count + 1
    assert live.verify(conn)["rows"] == 0
    assert live.setup_drill(conn, demo=True)["source"] == "demo"


def test_freeze_compares_four_completed_weeks_with_fixed_weights():
    day = trading_days()[200]
    rows = [
        {
            "day": day - timedelta(weeks=i),
            "lr": 0.8,
            "llm": 0,
            "base": 0.8,
            "outcome": 1,
            "weights": {
                "lr": 0.1,
                "llm": 0.8,
                "base": 0.1,
                "weighted_probability": 0.16,
                "fixed_probability": 1.6 / 3,
            },
        }
        for i in range(1, 5)
    ]
    result = weights.calculate(rows, 20, "live", weights.INITIAL, day)
    assert result["frozen"] and all(r["change"] == 0 for r in result["routes"])
    assert not weights.calculate(rows[:3], 20, "live", weights.INITIAL, day)["frozen"]
