"""事务回滚的数据库验收。覆盖审卡前不执行、真实只读连接、十题重算和登记。"""

import os
from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from psycopg.rows import dict_row

from backend.common import db, llm
from backend.common.context import RequestContext
from backend.query import api, generation, service
from backend.query.plan import query_rows
from backend.query.quiz import Q
from backend.query.report import export_report, report

URL = os.getenv("WORKBENCH_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="未提供专用测试库连接串")
CTX = RequestContext("research", datetime(2023, 1, 1, tzinfo=UTC), "9" * 32)


@pytest.fixture
def conn():
    with psycopg.connect(URL, row_factory=dict_row) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.execute("SET LOCAL ROLE fw_app")
        db.apply_context(conn, role=CTX.role, as_of=CTX.as_of)
        try:
            yield conn
        finally:
            conn.rollback()


@pytest.fixture
def readers(monkeypatch):
    base = URL.rsplit("@", 1)[1]
    monkeypatch.setenv("DATABASE_URL", "postgresql://fw_app@" + base)
    monkeypatch.setenv("ANALYST_DATABASE_URL", "postgresql://ro_analyst@" + base)


def template(plan, source):
    return {
        "plan": plan.model_dump(),
        "source": source,
        "model": "测试模型",
        "route": "test",
        "total_ms": 4,
        "cost_usd": "0.001",
    }


def test_real_readonly_refusal_and_immutable_refusal(readers):
    for identity in ("analyst", "app"):
        refusal = service.readonly_demo(CTX, identity)
        assert refusal["denied"] and "permission denied" in refusal["error"]
    with db.session(CTX, identity="analyst") as conn:
        assert conn.execute("SELECT current_user AS u").fetchone()["u"] == "ro_analyst"
        query_rows(conn, Q[0].gold, CTX.as_of)
        assert conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "4s"


def test_ten_questions_prior_snapshot_review_retry_and_metrics(conn, readers):
    run = uuid4().hex
    for no, q in enumerate(Q, 1):
        cache = template(q.trap or q.gold, "planted" if q.trap else "model")
        with (
            patch.object(generation, "cached", return_value=cache),
            patch.object(service, "read_numbers") as read,
        ):
            turn = service.start(conn, CTX, no=no, run=run)
            assert turn["decision"] is None
            assert service.start(conn, CTX, no=no, run=run)["id"] == turn["id"]
            read.assert_not_called()
        with pytest.raises(HTTPException):
            service.confirm(conn, RequestContext("product", CTX.as_of, "t"), turn["id"])
        with pytest.raises(HTTPException):
            service.turn(conn, turn["id"], RequestContext("research", None, "t"))
        if q.trap and no != 6:
            service.reject(conn, CTX, turn["id"], q.field, "按问题修正这项口径")
            with patch.object(
                generation, "model_draft", return_value=template(q.gold, "model")
            ) as chat:
                new = service.revise(conn, CTX, turn["id"])
                assert service.revise(conn, CTX, turn["id"])["id"] == new["id"]
                assert chat.call_count == 1
                assert chat.call_args.kwargs["comment"]["意见"] == "按问题修正这项口径"
            turn = new
        confirmed = service.confirm(conn, CTX, turn["id"])
        grade = confirmed["decision"]["grade"]
        assert grade["card_ok"] == (no != 6)
        assert service.confirm(conn, CTX, turn["id"]) == confirmed
    result = report(conn, CTX, run, record=True)
    summary = result["summary"]
    assert (summary["completed"], summary["correct"], summary["found"], summary["rate"]) == (
        10,
        9,
        5,
        90,
    )
    assert summary["first_correct"] == 4
    metrics = conn.execute(
        "SELECT metric,value FROM effect_metrics WHERE version=%s AND lesson=7", (run,)
    ).fetchall()
    assert len(metrics) == 6
    assert {r["metric"]: r["value"] for r in metrics}["答案和口径都对的比例"] == 90
    md = export_report(result, run)["markdown"]
    assert md.count("## 第 ") == 10 and "按问题修正这项口径" in md


def test_free_question_only_after_confirm(conn, readers):
    with patch.object(generation, "model_draft", return_value=template(Q[0].gold, "model")):
        draft = service.start(conn, CTX, "虚构样本中有多少家公司？")
    assert service.confirm(conn, CTX, draft["id"])["decision"]["grade"] is None

    with patch.object(db, "session", side_effect=AssertionError("重复确认不应再执行 SQL")):
        assert service.confirm(conn, CTX, draft["id"])["decision"]["rows"]


def test_actual_query_details_exclude_future_and_missing_values(conn):
    from datetime import timedelta

    from backend.query.plan import detail_rows
    from backend.query.quiz import events

    cutoff = CTX.as_of
    ids = []
    for lower, day in [(50, -1), (None, -1), (900, 1)]:
        aid = uuid4().hex
        ids.append(aid)
        t = cutoff + timedelta(days=day)
        conn.execute(
            """
            INSERT INTO raw_announcements (announcement_id, security_code, security_name, exchange,
                title, topic, official_url, announced_at, announcement_time_ms, available_at)
            VALUES (%s,'000000.SZ','示例企业','SZ','回购进展','share_buyback','https://example.invalid',%s,%s,%s)
        """,
            (aid, t, int(t.timestamp()) * 1000, t),
        )
        conn.execute(
            """
            INSERT INTO pit_buyback_events (announcement_id, security_code, model, prompt_version,
                evidence, stage, amount_lower)
            VALUES (%s,'000000.SZ','示例','test','{}','进展',%s)
        """,
            (aid, lower),
        )
    conn.execute("RESET ROLE")
    conn.execute("SET LOCAL ROLE ro_analyst")
    plan = events("avg_lower", security="000000.SZ")
    row = query_rows(conn, plan, cutoff)[0]
    assert row["answer"] == 50 and row["missing"] == 1
    assert [r["announcement_id"] for r in detail_rows(conn, plan, cutoff)] == [ids[0]]
    missing = events("missing_lower", security="000000.SZ")
    assert [r["announcement_id"] for r in detail_rows(conn, missing, cutoff)] == [ids[1]]


def test_query_refuses_miswired_analyst_account(readers, monkeypatch):
    monkeypatch.setenv("ANALYST_DATABASE_URL", os.environ["DATABASE_URL"])
    with pytest.raises(HTTPException, match="只读账号"):
        service.read_numbers(CTX, CTX.as_of, Q[0].gold, None)


def test_failed_revisions_do_not_disappear_from_per_question_cost(conn):
    q = Q[1]
    with patch.object(generation, "cached", return_value=template(q.trap, "planted")):
        draft = service.start(conn, CTX, no=2, run=uuid4().hex)
    with (
        patch.object(db, "session", return_value=nullcontext(conn)),
        patch.object(generation, "model_draft", side_effect=llm.LLMIncomplete()),
        pytest.raises(llm.LLMIncomplete),
    ):
        api.reject(draft["id"], api.Rejection(field="dedup", comment="每轮只算一次"), CTX)
    assert service.turn(conn, draft["id"], CTX)["decided"] == "reject"
    with patch.object(generation, "model_draft", return_value=template(q.gold, "model")):
        revised = service.revise(conn, CTX, draft["id"])
    assert revised["failed_retries"] == 1 and revised["total_ms"] >= 5
    # 网关调用记账缺失时，成功重试也不能把整问的费用当作已知。
    assert revised["cost_usd"] is None


def test_ten_answers_match_hand_counted_amendments_dates_and_amounts(conn):
    """五轮九公告：重复的更正和进展、两轮同公司、跨年挂网以及一份未披露。"""
    from decimal import Decimal

    cutoff = datetime.fromisoformat("2026-01-30T15:00:00+08:00")
    db.apply_context(conn, role="research", as_of=cutoff)
    # 三个尚未出现的虚构代码，避免真实库扩充影响“新增公司数”的预期。
    existing = {
        r["security_code"]
        for r in conn.execute("SELECT DISTINCT security_code FROM lesson_announcements")
    }

    def spare(prefix, exchange):
        candidates = (f"{prefix}{n:04}.{exchange}" for n in range(9999, 0, -1))
        return next(code for code in candidates if code not in existing)

    a, b, c = spare("09", "SZ"), spare("69", "SH"), spare("89", "BJ")

    def snapshot():
        return [query_rows(conn, q.gold, cutoff) for q in Q]

    before = snapshot()
    totals = conn.execute("""
        SELECT coalesce(sum(amount_upper),0) AS upper_sum, count(amount_upper) AS upper_n,
               coalesce(sum(amount_lower),0) AS lower_sum, count(amount_lower) AS lower_n
        FROM lesson_buybacks
    """).fetchone()
    fixes = [
        # 代码，预案日，挂网日，最新阶段，金额下限、上限。早期修订故意放不同数。
        (a, "2025-01-06", "2025-01-06", "预案", 1, 3),
        (a, "2025-01-06", "2025-01-07", "更正", 8, 12),
        (a, "2025-01-06", "2025-02-10", "进展", 45, 100),
        (a, "2025-01-06", "2025-03-10", "进展", 100, 180),
        (a, "2025-04-01", "2025-04-03", "终止", 10, 30),
        (b, "2025-04-02", "2025-04-02", "预案", 50, 100),
        (b, None, "2025-05-06", None, None, None),
        (c, "2024-12-25", "2024-12-31", "预案", 3, 9),
        (c, "2024-12-25", "2025-01-09", "更正", 0, 20),
    ]
    for code, plan_day, day, stage, lower, upper in fixes:
        aid = uuid4().hex
        late = day == "2024-12-31"
        announced = datetime.fromisoformat(day + ("T18:30+08:00" if late else "T15:00+08:00"))
        available = datetime.fromisoformat("2025-01-02T09:15+08:00") if late else announced
        conn.execute(
            """
            INSERT INTO raw_announcements (announcement_id, security_code, security_name, exchange,
                title, topic, official_url, announced_at, announcement_time_ms, available_at)
            VALUES (%s,%s,'虚构企业',%s,%s,'share_buyback','https://example.invalid',%s,%s,%s)
        """,
            (
                aid,
                code,
                code[-2:],
                "回购" + (stage or "公告"),
                announced,
                int(announced.timestamp()) * 1000,
                available,
            ),
        )
        conn.execute(
            """
            INSERT INTO pit_buyback_events (announcement_id, security_code, first_plan_date, stage,
                amount_lower, amount_upper, model, prompt_version, evidence)
            VALUES (%s,%s,%s,%s,%s,%s,'示例模型','test','{}')
        """,
            (aid, code, plan_day, stage, lower, upper),
        )
    conn.execute("RESET ROLE")
    conn.execute("SET LOCAL ROLE ro_analyst")
    after = snapshot()

    # 题1公司两家（A推两轮），题2五轮，题3四轮（保留未知阶段），题4一轮进展；
    # 题6全部九份在2025年可用；题9一轮下限未知；题10仅新增一家深市公司。
    for no, expected in [(1, 2), (2, 5), (3, 4), (4, 1), (6, 9), (9, 1), (10, 1)]:
        assert after[no - 1][0]["answer"] - before[no - 1][0]["answer"] == expected, f"第{no}题"
    assert after[0][0]["missing_dates"] - before[0][0]["missing_dates"] == 1

    # 题5、7的四个已披露上限手算合计330元，下限合计160元；0元要算，未知不算。
    for no, name, addition in [(5, "upper", 330), (7, "lower", 160)]:
        expected = (totals[name + "_sum"] + addition) / Decimal(totals[name + "_n"] + 4)
        assert abs(after[no - 1][0]["answer"] - expected) < Decimal("0.000001")
        assert after[no - 1][0]["missing"] - before[no - 1][0]["missing"] == 1

    # 题8按挂网年只新增八份：2024年末挂网的北市预案在题6计入，此处排除。
    old = {r["group_name"]: r["answer"] for r in before[7]}
    new = {r["group_name"]: r["answer"] for r in after[7]}
    assert {k: new[k] - old.get(k, 0) for k in ("SH", "SZ", "BJ")} == {"SH": 2, "SZ": 5, "BJ": 1}

    # 同一可手算公司，六个靶子分别跑出与正确口径不同的数字。
    for no, code, correct, planted in [
        (2, a, 2, 5),
        (3, a, 1, 2),
        (4, a, 1, 2),
        (5, a, 105, 55),
        (6, c, 2, 1),
        (7, b, 50, 25),
    ]:
        q = Q[no - 1]
        for plan, expected in [(q.gold, correct), (q.trap, planted)]:
            scoped = plan.model_copy(update={"security": code})
            assert query_rows(conn, scoped, cutoff)[0]["answer"] == expected, f"第{no}题"
