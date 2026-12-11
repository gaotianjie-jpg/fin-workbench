"""更正前后两次回放、来源核对、题目缺件和金额边界。测试案例均使用虚构公司。"""

import hashlib
import json
import os
from contextlib import nullcontext
from datetime import date
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from backend.buyback import FIELDS
from backend.common import db
from backend.common.context import RequestContext, request_context
from backend.extraction import desk_api, dictionary
from backend.pit import chain_api, chains, prepare


@pytest.fixture()
def conn():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("未提供专用测试库连接串 WORKBENCH_TEST_DATABASE_URL")
    with psycopg.connect(url, row_factory=dict_row) as connection:
        try:
            connection.execute("SET LOCAL ROLE fw_app")
            yield connection
        finally:
            connection.rollback()


def insert(conn, aid, code, day, plan, value, title):
    moment = chains.close_on(day)
    conn.execute("""
        INSERT INTO raw_announcements
            (announcement_id, security_code, security_name, exchange, title, topic, official_url,
             announced_at, announcement_time_ms, available_at)
        VALUES (%s,%s,'示例星河','SZ',%s,'share_buyback','https://example.invalid/',
                %s,%s,%s)
    """, (aid, code, title, moment, int(moment.timestamp() * 1000), moment))
    conn.execute("""
        INSERT INTO pit_buyback_events
            (announcement_id, security_code, first_plan_date, amount_lower, model, prompt_version, evidence)
        VALUES (%s,%s,%s,%s,'虚构模型','ref','{}')
    """, (aid, code, plan, value))


def test_replay_endpoints_score_and_order_by_availability(conn):
    app = FastAPI()
    app.include_router(chain_api.router)
    app.include_router(desk_api.router)
    ctx = RequestContext("research", None, uuid4().hex)
    app.dependency_overrides[request_context] = lambda: ctx
    client = TestClient(app)
    code = "000000.SZ"
    plan = date(2023, 1, 4)
    old, new = uuid4().hex, uuid4().hex
    # 故意先插修订稿，保证版本链按可用时间排，不能按自增编号倒推。
    insert(conn, new, code, date(2023, 1, 12), plan, 200, "关于回购方案的更正公告")
    insert(conn, old, code, date(2023, 1, 5), plan, 100, "关于回购股份方案的公告")
    record = (code, str(plan), old, new, 100, 200, "示例", "示例")
    prepare.register(conn, record)
    with pytest.raises(ValueError, match="不同的原件对照"):
        prepare.register(conn, (*record[:5], 201, *record[6:]))
    prepare.register(conn, record)
    discovered, missing = prepare.discover(conn)
    assert old in discovered[new]["old_ids"]
    assert {old, new} <= set(missing)
    params = {"security_code": code, "first_plan_date": str(plan)}
    with patch.object(chain_api.db, "session", side_effect=lambda *_: nullcontext(conn)):
        db.apply_context(conn, as_of=chains.close_on(date(2023, 1, 3)))
        assert client.get("/pit/chain", params=params).json() == {"items": []}
        assert not any(row["case_id"] == old for row in client.get("/pit/cases").json()["items"])
        db.apply_context(conn, as_of=chains.close_on(date(2023, 1, 11)))
        before = client.get("/pit/chain", params=params).json()["items"]
        assert [(r["announcement_id"], int(r["amount_lower"])) for r in before] == [(old, 100)]
        assert not any(row["case_id"] == old for row in client.get("/pit/cases").json()["items"])
        chosen = client.get("/pit/cases", params={"selected_id": old}).json()["items"]
        current = next(r for r in chosen if r["case_id"] == old)
        assert not any(r["case_id"] == new for r in client.get(
            "/pit/cases", params={"selected_id": new}).json()["items"])
        assert (current["field"], current["before_date"], current["after_date"]) == (None, None, None)
        assert client.post("/pit/score").json()["after"] == {"right": 0, "total": 0, "percent": None}
        db.apply_context(conn, as_of=chains.close_on(date(2023, 1, 13)))
        after = client.get("/pit/chain", params=params).json()["items"]
        assert [r["announcement_id"] for r in after] == [old, new]
        assert [int(r["amount_lower"]) for r in after] == [100, 200]
        assert [r["revision"] for r in after] == [2, 1]
        round_rows = client.get(f"/buyback/announcements/{new}/events").json()["round"]
        assert [r["id"] for r in round_rows] == [r["id"] for r in after]
        assert all({"event_id", "published_at", "has_original"} <= r.keys() for r in round_rows)
        result = client.post("/pit/score").json()
        assert result["before"] == result["after"] == {"right": 1, "total": 1, "percent": 100}
        for name in ["更正前读对比例", "更正后读对比例"]:
            metric = conn.execute("""
                SELECT sample_size, value FROM effect_metrics WHERE lesson=8 AND metric=%s
                ORDER BY id DESC LIMIT 1
            """, (name,)).fetchone()
            assert metric == {"sample_size": 1, "value": 100}


def test_replay_winner_is_independent_from_radar_latest_extraction(conn):
    code, plan, day = "000000.SZ", date(2023, 2, 1), date(2023, 2, 2)
    first, second = uuid4().hex, uuid4().hex
    insert(conn, first, code, day, plan, 100, "虚构预案")
    insert(conn, second, code, day, plan, 200, "虚构更正")
    conn.execute("""
        INSERT INTO pit_buyback_events
            (announcement_id, security_code, first_plan_date, amount_lower, model, prompt_version, evidence)
        VALUES (%s,%s,%s,300,'另一虚构模型','ref','{}')
    """, (second, code, date(2023, 2, 3)))
    db.apply_context(conn, as_of=chains.close_on(day))
    # 同时可用的两份公告只能有一个有效状态。另一模型把同一份公告归到了另一轮。
    state = conn.execute("SELECT * FROM lesson_buybacks WHERE security_code=%s AND first_plan_date=%s",
                         (code, plan)).fetchone()
    replay = chains.history(conn, code, plan)
    assert [(row["id"], row["announcement_id"]) for row in replay] == [(state["id"], second)]
    assert [row["announcement_id"] for row in chains.radar_history(conn, code, plan)] == [first]
    with patch.object(db, "session", return_value=nullcontext(conn)):
        detail = desk_api.announcement_events(second, None, event_id=state["id"])
    assert detail["first_plan_date"] == plan
    assert [row["event_id"] for row in detail["round"]] == [state["id"]]


def test_cached_answer_is_checked_against_current_pages_and_dictionary(conn, monkeypatch, tmp_path):
    aid = insert_source_with_original(conn)
    prompt, route, sha = "示例提示", "示例路由", "abc"
    monkeypatch.setattr(prepare, "load_announcement", lambda _: {"security_code": "000000.SZ", "sha256": sha})
    monkeypatch.setattr(prepare, "REPORTS", tmp_path)
    monkeypatch.setattr(prepare, "read_pages", lambda _: ["📌下限 1.25 亿元。"])
    digest = hashlib.sha256((sha + prompt + route).encode()).hexdigest()
    path = tmp_path / "originals" / f"{aid}-{digest[:16]}.json"
    path.parent.mkdir()
    raw = dict.fromkeys(FIELDS)
    data = {"announcement_id": aid, "model": "示例模型", "route": route, "prompt_version": "ref", "raw": raw}
    chosen = dictionary.BUILTIN[dictionary.BASE]
    with patch.object(db, "connect", return_value=nullcontext(conn)):
        for value, ok in [("25 亿元", False), ("1.25亿元", True)]:
            raw["amount_lower"] = {"value": value, "quote": "下限1.25亿元", "page": 1}
            path.write_text(json.dumps(data))
            assert prepare.restore_original(aid, route, chosen, prompt) == ok
        assert prepare.restore_original(aid, route, chosen, prompt)
        assert not prepare.restore_original(aid, route, dictionary.BUILTIN[dictionary.SUGGESTED], prompt)
        row = conn.execute("SELECT evidence FROM fn_buyback_event_stored(%s, 'ref', %s)",
                           (aid, data["model"])).fetchone()
        evidence = row["evidence"]["amount_lower"]
        assert (evidence["value_start"], evidence["value_end"]) == (5, 12)
        assert (evidence["quote_start"], evidence["quote_end"]) == (2, 12)


def insert_source_with_original(conn):
    aid = uuid4().hex
    moment = chains.close_on(date(2023, 1, 6))
    conn.execute("""
        INSERT INTO raw_announcements
            (announcement_id, security_code, security_name, exchange, title, topic, official_url,
             announced_at, announcement_time_ms, available_at)
        VALUES (%s,'000000.SZ','示例','SZ','回购','share_buyback','',%s,%s,%s)
    """, (aid, moment, int(moment.timestamp() * 1000), moment))
    return aid


def test_uncached_lesson_items_use_resumable_batch_runner(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(prepare.prompts, "get", lambda *_: SimpleNamespace(body="示例提示"))
    monkeypatch.setattr(dictionary, "for_prompt", lambda _: dictionary.BUILTIN[dictionary.BASE])
    monkeypatch.setattr(prepare, "restore_original", lambda aid, *_: aid == "done")
    specs = []

    def run(spec):
        specs.append(spec)
        return {"status": "finished", "run_id": 1, "failed": 0, "unavailable": 0, "total": 1, "verified": 1}

    monkeypatch.setattr(prepare.runner, "run", run)
    with patch.object(db, "connect") as connect:
        connect.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = []
        prepare.prepare_samples([("b", "route"), ("done", "route"), ("a", "route")])
        prepare.prepare_samples([("a", "route"), ("b", "route")])
    assert specs[0] == specs[1]
    assert specs[0].ids == ["a", "b"] and specs[0].save and specs[0].dict_version == dictionary.BASE
