"""隐名只改变身份字段，成对比较只计真实标签；数据库写入均在回滚事务内。"""

import os
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.catalog.rules import SHANGHAI
from backend.common import db, llm
from backend.predict import memory

EVENT = {"announcement_id": "demo06-记忆", "security_name": "虚构青柏", "security_code": "699900.SH",
         "available_at": datetime(2024, 1, 2, 9, 15, tzinfo=SHANGHAI),
         "title": "2024年虚构青柏（699900.SH）关于回购股份方案的公告", "amount_lower": 18219.13,
         "industry": "材料"}


def result(value=1, finish="stop", model="虚构教学模型"):
    return llm.LLMResult(text="", data={"wins": value}, purpose="predict_memory", route="测试",
                         trace_id="测试", model=model, finish_reason=finish)


def test_opaque_card_removes_all_identity_without_changing_other_facts():
    a, b = [memory.event_messages(EVENT, variant) for variant in ("named", "masked")]
    assert a[0] == b[0]
    named, masked = (v[1]["content"] for v in (a, b))
    assert all(key not in masked for key in ("虚构青柏", "699900", "2024", "demo06"))
    assert "材料" in masked and "18219.13" in masked and "预案" in masked
    assert named.replace("虚构青柏", "某公司").replace("699900.SH", "某代码").replace("2024", "某年") == masked


@pytest.mark.parametrize(("value", "finish"), [(True, "stop"), (2, "stop"), (1, "length"), ("1", "stop")])
def test_requires_complete_typed_vote(value, finish):
    with patch.object(llm, "chat", return_value=result(value, finish)), pytest.raises(llm.LLMBadResponse):
        memory.ask(EVENT, "masked", "测试")


def test_missing_model_keeps_answer_pending_and_unknown_usage_stays_unknown():
    with patch.object(llm, "chat", return_value=result(model=None)), pytest.raises(llm.LLMBadResponse):
        memory.ask(EVENT, "named", "测试")
    with patch.object(llm, "chat", return_value=result()):
        answer, vote = memory.ask(EVENT, "named", "测试")
    assert vote == 1
    assert answer.cost_usd is None and answer.ttft_ms is None and answer.reasoning_tokens is None


def test_comparison_counts_only_matching_pairs_and_reports_cutoff_groups():
    rows = []
    for key, offset, actual, named, masked in [("a", 0, 1, 1, 0), ("b", 10, 0, 0, 0),
                                            ("c", 20, None, 0, 0), ("d", 30, 1, 0, None),
                                            ("e", 40, 1, 1, 1)]:
        for variant, vote in [("named", named), ("masked", masked)]:
            if vote is not None:
                rows.append({"announcement_id": key, "available_at": EVENT["available_at"] + timedelta(days=offset),
                             "variant": variant, "repeat": 1, "judgment": vote, "outcome": actual,
                             "model": "另一模型" if key == "e" and variant == "masked" else "虚构教学模型"})
    report = memory.summarize_rows(rows, cutoff=date(2024, 1, 3), noise_pp=8)
    assert (report["pairs"], report["unscored"], report["events"]) == (2, 3, 2)
    assert (report["named_accuracy"], report["masked_accuracy"], report["gap_pp"]) == (1, .5, 50)
    assert report["before"]["gap_pp"] == 100 and report["after"]["gap_pp"] == 0
    assert "存在记忆影响迹象" in report["conclusion"]
    assert memory.summarize_rows([])["gap_pp"] is None


@pytest.fixture
def conn():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("未设置工作流测试数据库")
    with psycopg.connect(url, row_factory=dict_row) as connection:
        try:
            yield connection
        finally:
            connection.rollback()


def test_paired_batch_resumes_single_missing_answer_and_masks_future(conn):
    key, batch = "demo06-memory-" + uuid4().hex, "memory-test-" + uuid4().hex
    conn.execute("""
        INSERT INTO raw_announcements (announcement_id,security_code,exchange,title,topic,official_url,
            security_name,announcement_time_ms,announced_at,available_at)
        VALUES (%s,'699900.SH','SH',%s,'share_buyback','urn:demo:06','虚构青柏',
            1704124800000,'2024-01-02T00:00:00+08','2024-01-02T09:15:00+08')
    """, (key, EVENT["title"]))
    conn.execute("SET LOCAL ROLE fw_app")
    with patch.object(memory, "_candidates", return_value=[{"announcement_id": key, "outcome": 1}]), \
         patch.object(db, "session", side_effect=lambda: nullcontext(conn)), \
         patch.object(llm, "chat", side_effect=[result(1), llm.LLMRateLimited(), result(0)]) as gateway:
        with pytest.raises(llm.LLMRateLimited):
            memory.run_batch(limit=1, batch=batch)
        assert memory.summary(conn, batch)["pairs"] == 0
        r = memory.run_batch(limit=1, batch=batch)
        assert gateway.call_count == 3
        assert (r["pairs"], r["gap_pp"]) == (1, 100)
        assert memory.run_batch(limit=1, batch=batch) == r and gateway.call_count == 3
        assert memory.latest_batch(conn, "first_plan", "title") == batch
        assert conn.execute("SELECT count(*) AS n FROM effect_metrics WHERE version=%s",(batch,)).fetchone()["n"] == 1
        with pytest.raises(ValueError, match="批次"):
            memory.run_batch(limit=2, batch=batch)
        assert conn.execute("SELECT value FROM effect_metrics WHERE version=%s AND lesson=12",
                            (batch,)).fetchone()["value"] == 100
        db.apply_context(conn, as_of=EVENT["available_at"] + timedelta(days=20))
        assert memory.summary(conn, batch)["named_answers"] == 0
        assert memory.live_judgment(conn, key) is None


def test_memory_pool_and_weights_stay_on_frozen_replay(conn):
    from psycopg.types.json import Jsonb

    from backend.predict.weights import _replay

    conn.execute("SET LOCAL ROLE fw_app")
    key, batch = "虚构记忆组" + uuid4().hex, "fixture-" + uuid4().hex

    def replay(pool, features, probability):
        config = {"pool": pool, "feature_set": features, "horizon": 20}
        rid = conn.execute("INSERT INTO predict_runs(kind,config) VALUES('replay',%s) RETURNING id",
                           (Jsonb(config),)).fetchone()["id"]
        conn.execute("""
            INSERT INTO predict_replay_predictions (run_id,announcement_id,security_code,available_at,
                entry_date,horizon_days,segment,probability,base_probability,outcome,stock_return,industry_return)
            VALUES (%s,%s,'699900.SH','2024-01-02T09:15:00+08','2024-01-02',20,'tune',%s,.5,1,.2,.1)
        """, (rid, key, probability))
        return rid

    chosen = replay("first_plan", "title", .27)
    replay("all", "title", .87)
    replay("first_plan", "extract", .99)
    assert memory._candidates(conn, 2, False, "first_plan", "title") == [
        {"announcement_id": key, "outcome": 1, "run_id": chosen}]
    conn.execute("""
        INSERT INTO predict_runs(kind,label,config) VALUES ('memory_sample',%s,%s)
    """, (batch, Jsonb({"replay_run_id": chosen, "settings": {"pool": "first_plan", "feature_set": "title"},
                        "sample": [{"announcement_id": key}]})))
    conn.execute("""
        INSERT INTO predict_llm_judgments(batch,announcement_id,variant,horizon_days,route,model,
                 judgment,outcome,available_at) VALUES (%s,%s,'masked',20,'测试','虚构',1,1,'2024-01-02')
    """, (batch, key))
    replay("first_plan", "title", .05)
    assert len(_replay(conn, 20, batch)) == 1
    assert float(_replay(conn, 20, batch)[0]["lr"]) == .27
