"""时点边界、按期限评分、回测开封和审查，用虚构公告在事务内验收。"""

import os
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.catalog.rules import SHANGHAI
from backend.common import db
from backend.predict import backtest, model
from backend.predict.market import Market, trading_days
from backend.predict.titles import stage_of
from tests.predict_demo import load_demo


def moment(day, hour, minute=0):
    return datetime(2024, 3, day, hour, minute, tzinfo=SHANGHAI)


def quote(day, price, sector="星河器材", index=100, code="699999.SH"):
    return {
        "trade_date": date(2024, 3, day),
        "adjusted_close": Decimal(price),
        "turnover": Decimal(150000),
        "sw_level1_industry": sector,
        "industry_index_level": Decimal(index),
        "security_code": code,
    }


def test_exact_close_price_boundary_and_future_bar_cannot_change_features():
    market = Market()
    event = {
        "security_code": "699999.SH",
        "available_at": moment(5, 15),
        "title": "虚构星河公司首次回购公告",
    }
    market.add(quote(4, 100))
    before = model.feature_row(market, event)
    market.add(quote(5, 500, sector="新行业"))
    market.add(quote(6, 300, sector="新行业", index=55))
    assert model.feature_row(market, event) == before
    assert market.prior_date(moment(5, 16, 30)) == date(2024, 3, 4)
    assert market.prior_date(moment(5, 16, 31)) == date(2024, 3, 5)
    assert market.entry_date(moment(5, 9, 15)) == date(2024, 3, 5)
    assert market.entry_date(moment(5, 15)) == date(2024, 3, 6)
    # 原行业基准由其他成员补齐，不能把不同行业的两天指数相除。
    market.add(quote(6, 33, code="699998.SH", index=100))
    market.add(quote(7, 303, sector="新行业", index=22))
    assert market.label("699999.SH", moment(5, 15), 1) is None
    market.add(quote(7, 33, code="699998.SH", index=102))
    label = market.label("699999.SH", moment(5, 15), 1)
    assert label["stock_return"] == Decimal(".01")
    assert label["industry_return"] == Decimal(".02")
    assert label["outcome"] == 0
    assert label["known_at"] == moment(7, 16, 30)


def test_price_cap_adjustment_is_a_buyback_notice():
    assert stage_of("虚构星河公司关于权益分派后调整股份回购价格上限的公告") == "adjust"
    assert stage_of("虚构星河公司关于调整限制性股票回购价格的公告") == "restricted"


def test_calibration_weighted_absolute_gap_and_end_bins():
    value = model.scores([1, 0, 1, 1], [0.7, 0.7, 1.0, 0.9])
    assert value["n"] == 4
    assert value["bins"][7]["n"] == 2 and value["bins"][7]["actual"] == 0.5
    assert value["bins"][9]["n"] == 2
    assert value["ece"] == pytest.approx((0.2 * 2 + 0.05 * 2) / 4)
    assert value["brier"] == pytest.approx((0.09 + 0.49 + 0 + 0.01) / 4)
    assert model.scores([], [])["brier"] is None


def test_inference_uses_only_training_vocabulary_and_scaler():
    params = model.fit([{"涨跌": -0.3}, {"涨跌": 0.3}], [0, 1])
    assert params["means"] == [0]
    p, q = model.predict(params, [{"涨跌": 0.5}, {"涨跌": 0.5, "未见过的行业": 1}])
    assert 0.5 < p == q < 1


@pytest.fixture
def conn():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("未提供专用测试库")
    with psycopg.connect(url, row_factory=dict_row) as c:
        try:
            load_demo(c)
            c.execute("SET LOCAL ROLE fw_app")
            yield c
        finally:
            c.rollback()


def test_pit_queries_filter_quotes_announcements_and_future_extractions(conn):
    e = conn.execute("""
        SELECT announcement_id, security_code, available_at FROM raw_announcements
        WHERE announcement_id LIKE 'demo06-%' ORDER BY available_at LIMIT 1
    """).fetchone()
    from datetime import timedelta

    db.apply_context(conn, as_of=e["available_at"] - timedelta(seconds=1))
    assert not backtest._events(conn, "demo")
    assert model.extraction_for(conn, e) is None
    market = Market.load(conn, [e["security_code"]])
    assert max(market.bars[e["security_code"]]) < e["available_at"].date()
    db.apply_context(conn, as_of=e["available_at"])
    assert model.extraction_for(conn, e)["amount_lower"] > 0


def test_gold_announcements_are_excluded_from_rolling_training_and_extract_pilot(conn):
    from backend.predict import extract

    split = backtest.prepare(conn, "demo", step="split")["split"]
    rows = backtest._samples(conn, split, "demo", "title", 20)
    keys = [next(row["announcement_id"] for row in rows if row["segment"] == segment)
            for segment in ("train", "tune")]
    conn.execute("INSERT INTO eval_sets(name,kind) VALUES ('gold','gold') ON CONFLICT DO NOTHING")
    conn.execute("""INSERT INTO eval_set_items(set_name,announcement_id,stratum,ordinal)
                    SELECT 'gold',key,'演练',ordinal FROM unnest(%s::text[]) WITH ORDINALITY AS g(key,ordinal)""",
                 (keys,))
    eligible = backtest._samples(conn, split, "demo", "title", 20)
    assert {r["announcement_id"] for r in rows} - {r["announcement_id"] for r in eligible} == set(keys)
    with patch.object(backtest, "_samples", return_value=eligible):
        ids = [r["announcement_id"] for r in rows]
        conn.execute("RESET ROLE")
        conn.execute("""UPDATE raw_announcements SET local_path='演练.pdf',sha256=repeat('a',64)
                        WHERE announcement_id=ANY(%s)""", (ids,))
        chosen = extract.sample_ids(conn, split)
        assert len(chosen) == 18 and set(chosen).isdisjoint(keys)
        assert chosen == extract.sample_ids(conn, split)


def test_prepare_checks_audit_and_single_opening(conn):
    start_rows = conn.execute("SELECT count(*) AS n FROM prediction_signal_ledger").fetchone()["n"]
    view = backtest.prepare(conn, "demo")
    assert backtest.prepare(conn, "demo") == view
    assert view["opening"] is None
    split = view["split"]
    days = trading_days()
    assert days.index(split["tune_start"]) - days.index(split["train_end"]) - 1 == 20
    assert days.index(split["sealed_start"]) - days.index(split["tune_end"]) - 1 == 20
    assert (
        conn.execute("SELECT count(*) AS n FROM prediction_signal_ledger").fetchone()["n"]
        == start_rows
    )
    for score in view["replay"]:
        assert score["n"] == score["model"]["n"] == score["base"]["n"]
        assert score["model"]["n"] == sum(b["n"] for b in score["model"]["bins"])
    rows = conn.execute(
        """
        SELECT p.* FROM predict_replay_predictions p JOIN predict_runs r ON r.id=p.run_id
        WHERE r.config->>'split_id'=%s AND p.horizon_days=20 ORDER BY available_at,announcement_id
    """,
        (str(split["id"]),),
    ).fetchall()
    assert all(r["segment"] == "tune" and r["entry_date"] < split["sealed_start"] for r in rows)
    score = view["replay"][-1]
    for k, field in (("model", "probability"), ("base", "base_probability")):
        recomputed = model.scores([r["outcome"] for r in rows], [r[field] for r in rows])
        assert score[k]["brier"] == pytest.approx(recomputed["brier"])
        assert score[k]["ece"] == pytest.approx(recomputed["ece"])
    checks = backtest.destructive(conn, "demo")
    assert backtest.destructive(conn, "demo") == checks
    assert checks["shuffled"] != checks["original"] and checks["delayed"] != checks["original"]
    report = view["report"]
    assert report["clean"] - report["original"] == pytest.approx(report["delta"])
    assert "answer" not in report
    attempt = backtest.audit(conn, report["run_id"], ["D", "E", "E"], "research")
    assert (attempt["found"], attempt["planted"], attempt["false_alarms"]) == (1, 3, 1)
    all_found = backtest.audit(conn, report["run_id"], ["C", "B", "E"], "research")
    assert all_found["found"] == 3 and all_found["false_alarms"] == 0
    names = {
        r["metric"]
        for r in conn.execute(
            """
        SELECT metric FROM effect_metrics WHERE version=%s AND stage='predict'
    """,
            (score["version"],),
        )
    }
    assert len(names) == 18
    with patch.object(model, "fit", side_effect=AssertionError("开封时不能重训")):
        opening = backtest.open_seal(conn, "research", "demo")
    assert opening["result"]["n"] > 0
    with pytest.raises(ValueError, match="已开封"):
        backtest.open_seal(conn, "research", "demo")
    assert backtest.dashboard(conn, "demo")["opening"] == opening
    assert not backtest.dashboard(conn, "demo", "extract")["opening"]["matches_selection"]
    assert (
        conn.execute(
            """
        SELECT count(DISTINCT metric) AS n FROM effect_metrics
        WHERE version=%s AND metric LIKE '演练·封存20日%%'
    """,
            (score["version"],),
        ).fetchone()["n"]
        == 4
    )
    with pytest.raises(psycopg.Error), conn.transaction():
        conn.execute("UPDATE predict_seal_openings SET result='{}'")
    db.apply_context(conn, as_of=moment(5, 15))
    assert backtest.dashboard(conn, "demo")["split"] is None
    for f in (backtest.prepare, backtest.destructive):
        with pytest.raises(ValueError, match="历史时点"):
            f(conn, "demo")
