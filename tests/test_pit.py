"""用真实事务验证每个取数入口、时间边界、试读靶和效果登记。"""

import ast
import os
import re
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from backend import main
from backend.catalog.rules import SHANGHAI, TradingCalendar, available_at
from backend.common import db
from backend.pit import future, rules

ROOT = Path(__file__).resolve().parents[1]
EVENT_NAME = re.compile(r"\bpit_buyback_events\b", re.IGNORECASE)
INSERT_EVENT = re.compile(r"\binsert\s+into\s+(?:public\s*\.\s*)?pit_buyback_events\b", re.IGNORECASE)


def test_backend_reads_use_only_the_pit_entry():
    for path in (ROOT / "backend").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            value = node.value.replace('"', "").strip()
            if value in ("## pit_buyback_events", "核对全过的写进 pit_buyback_events"):
                # 数据字典标题和 extract-batch --help 的选项说明。
                continue
            if (path.relative_to(ROOT).as_posix() == "backend/query/service.py"
                    and value == "UPDATE public.pit_buyback_events SET stage='课堂测试' WHERE false"):
                continue
            # 允许写入语句的目标位置。子查询、逗号连接或动态 SQL 里的底表名仍会被发现。
            assert not EVENT_NAME.search(INSERT_EVENT.sub("", value)), (
                f"{path}:{node.lineno} 直接使用回购底表，请改用时点入口"
            )


@pytest.fixture
def conn():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("缺少专用数据库连接")
    with psycopg.connect(url, row_factory=dict_row) as connection, connection.transaction(force_rollback=True):
        connection.execute("SET LOCAL ROLE fw_app")
        yield connection


@pytest.fixture
def client(conn):
    @contextmanager
    def session(ctx=None, **kwargs):
        if ctx:
            kwargs.update(role=ctx.role, as_of=ctx.as_of, trace_id=ctx.trace_id)
        db.apply_context(conn, **kwargs)
        yield conn

    with (patch.object(db, "session", session), patch.object(db, "connect", return_value=nullcontext(conn)),
          TestClient(main.app) as http):
        yield http


def insert_source(conn, moment, exchange):
    aid = "test-" + uuid4().hex
    when = available_at(moment, TradingCalendar.load(), exchange)
    conn.execute("""
        INSERT INTO raw_announcements(announcement_id, security_code, security_name, exchange,
            title, topic, official_url, announced_at, announcement_time_ms, available_at)
        VALUES(%s,%s,'课堂虚构公司',%s,'课堂样本','share_buyback','',%s,%s,%s)
    """, (aid, "000000." + exchange, exchange, moment, int(moment.timestamp() * 1000), when))
    return aid, when


def test_replay_is_enforced_before_source_or_model(conn, client):
    aid, when = insert_source(conn, datetime(2025, 6, 3, 18, tzinfo=SHANGHAI), "SZ")
    early = {"X-Workbench-As-Of": (when - timedelta(microseconds=1)).isoformat()}
    base = f"/announcements/{aid}"
    with patch("backend.extraction.service.llm.chat") as gateway:
        for path in [base, base + "/pages", base + "/pdf", f"/pit/announcement/{aid}",
                     f"/buyback/announcements/{aid}/events"]:
            assert client.get(path, headers=early).status_code == 404
        assert client.post(base + "/extract", headers=early).status_code == 404
        gateway.assert_not_called()
    listing = client.get("/announcements?q=课堂样本&count=true", headers=early).json()["items"]
    assert aid not in {r["announcement_id"] for r in listing}
    now = {"X-Workbench-As-Of": when.isoformat()}
    result = client.get(f"/pit/announcement/{aid}", headers=now).json()
    assert result["event_at"] is None and result["ingested_at"]
    assert datetime.fromisoformat(result["available_at"]) == when
    assert "收盘后" in result["reason"]
    assert client.get(base, headers=now).status_code == 200


def test_probe_uses_real_rows_which_rollback_and_records_metric(conn, client):
    conn.execute("DELETE FROM lesson_future_targets")
    headers = {"X-Workbench-As-Of": future.CUTOFF.isoformat()}
    assert client.post("/pit/future", headers=headers).status_code == 409
    future.setup(conn)
    future.setup(conn)
    assert client.post("/pit/future").status_code == 409
    r = client.post("/pit/future", headers=headers).json()
    assert (r["total"], r["visible"], r["unfiltered"], r["by_announcement"], r["by_announced_time"]) == (10, 0, 10, 8, 4)
    assert conn.execute("SELECT count(*) AS n FROM raw_announcements WHERE topic='lesson08'").fetchone()["n"] == 0
    metric = conn.execute("SELECT * FROM effect_metrics WHERE stage='pit' AND lesson=8 ORDER BY id DESC LIMIT 1").fetchone()
    assert (metric["value"], metric["sample_size"]) == (0, 10)


def test_stats_computes_rule_delta_from_original_clock(conn, client):
    before = client.get("/pit/stats").json()
    for day, exchange in [(3, "SZ"), (3, "BJ"), (1, "SH")]:
        insert_source(conn, datetime(2025, 6, day, tzinfo=SHANGHAI), exchange)
    after = client.get("/pit/stats").json()
    assert after["total"] - before["total"] == 3 and after["changed"] - before["changed"] == 1
    assert sum(x["midnight"] for x in after["items"]) - sum(x["midnight"] for x in before["items"]) == 3
    card = client.get("/pit/rules").json()
    result = client.post("/pit/rules/confirm", headers={"X-Workbench-Role":"product"}).json()
    assert result["rules"] == card["rules"] and result["confirmed_at"]
    entry = conn.execute("SELECT role_code, context FROM feedback WHERE object_type='pit_rule_card' ORDER BY id DESC LIMIT 1").fetchone()
    assert entry["role_code"] == "product" and entry["context"]["rules"] == card["rules"]


@pytest.mark.parametrize("day,hour,minute,exchange,reason", [
    (3,15,0,"SZ","当天 15:00"), (3,15,1,"SZ","收盘后"), (1,12,0,"SH","当天休市"),
    (3,0,0,"SH","当日 09:15"), (1,0,0,"SZ","顺延"), (3,0,0,None,"待核实"),
])
def test_explain_four_times(day, hour, minute, exchange, reason):
    cal = TradingCalendar.load()
    source = datetime(2025, 6, day, hour, minute, tzinfo=SHANGHAI)
    row = {"announced_at": source, "exchange": exchange, "available_at": available_at(source, cal, exchange)}
    assert reason in rules.explanation(row, cal)
