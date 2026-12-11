"""对账的一一配对、未知数、时点隔离、幂等登记和面向学员的报告。"""

import json
import os
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from backend import main
from backend.buyback import FIELDS as BUYBACK_FIELDS
from backend.common import db
from backend.common.context import SHANGHAI
from backend.reconciliation import api, seed
from backend.reconciliation.service import FIELDS, compare, grouped, normalized, prepare

DAY = date(2020, 3, 2)
STAMP = datetime(2020, 3, 2, 15, tzinfo=SHANGHAI)
SOURCE = {"interface": "stock_repurchase_em", "rows": 1, "codes": 1, "sha256": "0" * 64}


def their(code="011111", amount="10.20", plan="2020-01-01"):
    row = dict.fromkeys(FIELDS.values(), "")
    row.update(
        {
            "股票代码": code,
            "最新公告日期": str(DAY),
            "回购起始时间": plan,
            "实施进度": "实施中",
            "计划回购金额区间-上限": amount,
        }
    )
    return normalized(row)


def ours(code="011111", amount=Decimal("10.2"), key="例1", plan=None):
    row = dict.fromkeys(FIELDS)
    row.update(
        code=code,
        day=DAY,
        first_plan_date=plan,
        announcement_id=key,
        event_id=1,
        amount_upper=amount,
    )
    return row


def test_exact_decimal_and_existence_without_numbers():
    assert compare([ours()], [their()])[1]["fields"][0]["equal"]
    assert compare([ours(amount=Decimal("10.21"))], [their()])[0] == "different"
    assert compare([ours(amount=0)], [their(amount="")])[1]["fields"] == []
    assert compare([ours(amount=None)], [their(amount="0")])[1]["fields"] == []
    assert compare([ours(amount=1)], [their(amount="0")])[0] == "different"
    rows = list(
        grouped([ours(), ours(code="011112"), ours(key="例2")], [their(), their(code="011113")])
    )
    assert [r[2] for r in rows] == ["matched", "ours_only", "theirs_only"]
    assert len(rows[0][3]) == 2 and not rows[0][4]["fields"]


def test_ambiguous_dates_do_not_borrow_numbers_from_other_plan():
    left = [ours(plan=DAY)]
    assert not compare(left, [their()])[1]["fields"]
    assert not compare(left, [their(plan=str(DAY)), their(plan=str(DAY))])[1]["fields"]
    assert not compare(left + [ours(plan=DAY, key="例2")], [their(plan=str(DAY))])[1]["fields"]
    assert len(compare(left, [their(plan=str(DAY)), their()])[1]["fields"]) == 1


def test_invalid_dates_codes_money_rejected():
    with pytest.raises(ValueError):
        their(code="001")
    with pytest.raises(ValueError):
        their(amount="NaN")
    with pytest.raises(ValueError):
        their(plan="2020-02-30")


def test_frozen_answers_rechecked_from_raw_and_missing_model_is_not_stored(tmp_path, monkeypatch):
    quote = "示例企业拟回购25万元。"
    rows = []
    for key, amount, model in [("完整", "25万元", "样本模型"), ("部分", "5万元", "样本模型"),
                               ("缺模型", "25万元", None)]:
        raw = dict.fromkeys(BUYBACK_FIELDS)
        raw["amount_upper"] = {"value": amount, "page": 1, "quote": quote}
        rows.append({"announcement_id": key, "model": model, "verified": True,
                     "prompt_version": "ref", "raw": raw})
    path = tmp_path / "sample.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    item = {"available_at": STAMP, "topic": "share_buyback", "code_needs_review": False,
            "security_code": "011111.SZ"}
    monkeypatch.setattr(seed, "load_announcement", lambda key, conn: item)
    monkeypatch.setattr(seed, "read_pages", lambda item: ["📄" + quote])
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {"id": 1, "t": STAMP}
    summary = seed.load(conn, path)
    assert summary["本次装载"] == 1 and set(summary["未装载"]) == {"部分", "缺模型"}
    writes = [args.args[1] for args in conn.execute.call_args_list if "INSERT INTO pit_buyback_events" in args.args[0]]
    assert len(writes) == 1 and writes[0]["announcement_id"] == "完整"
    evidence = writes[0]["evidence"].obj["amount_upper"]
    assert evidence["quote_start"] == 2
    assert evidence["value_end"] - evidence["value_start"] == len("25万元")


@pytest.fixture
def connection():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("未提供专用测试库")
    conn = psycopg.connect(url, row_factory=dict_row)
    try:
        conn.execute("SET LOCAL ROLE fw_app")
        yield conn
    finally:
        conn.rollback()
        conn.close()


def test_reconcile_then_filter_review_and_export_same_snapshot(connection):
    conn = connection
    aid = uuid4().hex
    conn.execute(
        """
        INSERT INTO raw_announcements(announcement_id,security_code,security_name,exchange,title,
            topic,official_url,announced_at,announcement_time_ms,available_at)
        VALUES (%s,'011111.SZ','示例科技','SZ','回购','share_buyback','example.invalid',%s,%s,%s)
    """,
        (aid, STAMP, int(STAMP.timestamp()) * 1000, STAMP),
    )
    conn.execute(
        """
        INSERT INTO pit_buyback_events(announcement_id,security_code,amount_upper,prompt_version,model,evidence)
        VALUES (%s,'011111.SZ',11,'ref','示例','{}')
    """,
        (aid,),
    )
    rid = prepare(conn, [their(), their(code="011113")], SOURCE, STAMP, DAY, DAY)
    assert prepare(conn, [their(), their(code="011113")], SOURCE, STAMP, DAY, DAY) == rid
    assert (
        conn.execute(
            "SELECT reconciliation_status AS s FROM raw_announcements WHERE announcement_id=%s",
            (aid,),
        ).fetchone()["s"]
        == "different"
    )
    effect = conn.execute(
        "SELECT value,sample_size FROM effect_metrics WHERE stage='reconcile' AND version=%s",
        (f"证券日/{rid}",),
    ).fetchall()
    assert len(effect) == 1 and effect[0]["value"] == 0 and effect[0]["sample_size"] == 2
    # 单个事务内模拟多个请求：为测试记录一个晚于所有测试写入的“现在”。
    now = conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"] + timedelta(days=1)

    @contextmanager
    def session(ctx):
        db.apply_context(conn, role=ctx.role, as_of=ctx.as_of or now)
        yield conn

    client = TestClient(main.app)
    with patch.object(api.db, "session", session):
        result = client.get("/reconciliation", params={"run": rid, "status": "different"}).json()
        assert result["stats"]["fields"] == 1 and result["stats"]["counts"]["theirs_only"] == 1
        assert result["items"][0]["announcement_ids"] == [aid]
        body = {"run": rid, "code": "011111", "day": str(DAY), "reason": "definition"}
        assert client.post("/reconciliation/reviews", json=body).status_code == 200
        report = client.get("/reconciliation/export", params={"run": rid})
        assert report.status_code == 200 and "attachment" in report.headers["content-disposition"]
        assert (
            aid in report.text
            and "口径不同 1 个证券日" in report.text
            and "11 / 10.20" in report.text
        )
        headers = {"X-Workbench-As-Of": "2019-01-01"}
        invisible = client.get("/reconciliation", params={"run": rid}, headers=headers)
        missing = client.get("/reconciliation", params={"run": -1}, headers=headers)
        assert invisible.status_code == missing.status_code == 404
        assert invisible.json() == missing.json()
        assert client.get("/reconciliation", headers=headers).json()["run"] is None
        assert (
            client.get("/reconciliation/export", params={"run": rid}, headers=headers).status_code
            == 404
        )
        assert client.post("/reconciliation/reviews", json=body, headers=headers).status_code == 409

    # 同一范围先换一份第二来源，再重新装载旧样本。最新展示与原目录状态应一起切回。
    db.apply_context(conn)
    changed = prepare(conn, [their(amount="11")], SOURCE, STAMP, DAY, DAY)
    assert changed != rid

    def current_status():
        return conn.execute(
            "SELECT reconciliation_status AS s FROM raw_announcements WHERE announcement_id=%s",
            (aid,),
        ).fetchone()["s"]

    assert current_status() == "matched"
    restored = prepare(conn, [their(), their(code="011113")], SOURCE, STAMP, DAY, DAY)
    assert restored > changed and current_status() == "different"
    assert (
        conn.execute("SELECT max(id) AS id FROM reconciliation_runs").fetchone()["id"] == restored
    )
    assert prepare(conn, [their(), their(code="011113")], SOURCE, STAMP, DAY, DAY) == restored


def test_incomplete_second_source_never_becomes_cached_snapshot(tmp_path):
    from unittest.mock import Mock

    import akshare
    import pandas as pd
    from akshare.utils import http

    from backend.reconciliation.__main__ import download

    # 两页采集过程中来源变化，只取到一行；不应以“我方独有”为名发布另一行的假差异。
    source = pd.DataFrame([{"股票代码": "011111"}])
    response = Mock()
    response.json.return_value = {"result": {"count": 2}}
    target = tmp_path / "snapshot.csv"
    with (
        patch.object(akshare, "stock_repurchase_em", return_value=source),
        patch.object(http, "get", return_value=response),
        pytest.raises(ValueError, match="实际取得 1 行"),
    ):
        download(target)
    assert not target.exists()
