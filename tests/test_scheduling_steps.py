"""每日七步、断网靶子和非空业务结果的同日重跑核对。"""

import hashlib
import io
import os
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.buyback import FIELDS
from backend.catalog import fetch_pdfs
from backend.common import llm
from backend.evals import runner
from backend.extraction import dictionary, service
from backend.scheduling import steps

DAY = date(2025, 3, 4)


def test_outage_is_per_run_and_live_requires_explicit_configuration(monkeypatch):
    monkeypatch.delenv("SCHEDULING_LIVE", raising=False)
    with pytest.raises(steps.StepError, match="模拟断网"):
        steps.run_step(DAY, "catalog", mode="outage")
    with pytest.raises(steps.StepError, match="实源采集未启用"):
        steps.run_step(DAY, "catalog", mode="live")
    monkeypatch.setattr(steps, "_catalog", lambda day, mode: f"{day}/{mode}")
    assert steps.run_step(DAY, "catalog") == {"status": "success", "message": "2025-03-04/archive"}


def test_missing_optional_command_skips_and_present_receives_window(monkeypatch):
    monkeypatch.setattr(steps.shutil, "which", lambda command: None)
    for step, name in steps.COMMANDS.items():
        monkeypatch.setattr(steps, "_catalog_counts", lambda *args: "差额 0 组")
        result = steps.run_step(DAY, step)
        assert result["status"] == "skipped" and name in result["message"]
    calls = Mock()
    monkeypatch.setattr(steps.subprocess, "run", calls)
    monkeypatch.setattr(steps.shutil, "which", lambda command: "/bin/" + command)
    assert steps.run_step(DAY, "parse", slot="21:00")["status"] == "success"
    calls.assert_called_once_with(["/bin/fw-schedule-parse", "--day", str(DAY),
                                  "--start", "2025-03-03", "--end", "2025-03-05",
                                  "--mode", "archive", "--slot", "21:00"], check=True)


def test_archive_does_not_start_the_model_or_write_events(monkeypatch):
    process = Mock()
    monkeypatch.setattr("backend.scheduling.extract.process", process)
    for step in ("extract", "store"):
        assert steps.run_step(DAY, step)["status"] == "skipped"
    process.assert_not_called()


def test_live_catalog_delegates_three_shanghai_days(monkeypatch):
    calls = Mock()
    monkeypatch.setenv("SCHEDULING_LIVE", "1")
    monkeypatch.setattr(steps.subprocess, "run", calls)
    steps.run_step(date(2024, 1, 1), "catalog", mode="live")
    assert calls.call_args.args[0][-6:] == ["--start", "2023-12-31", "--end", "2024-01-02", "--pdf", "none"]


def test_bad_original_stops_the_run(monkeypatch):
    monkeypatch.setattr(steps, "open_original", lambda row: nullcontext(io.BytesIO(b"changed")))
    with pytest.raises(steps.StepError, match="SHA-256"):
        steps._check_original({"announcement_id": "fiction", "sha256": hashlib.sha256(b"original").hexdigest()})


def test_percentage_detects_changed_contents_and_ignores_empty_sets(monkeypatch):
    calls, metric = Mock(), Mock()
    monkeypatch.setattr(steps, "run_step", lambda day, step, *, mode, slot: calls(step, slot) or {})
    calls.return_value = {}
    monkeypatch.setattr(steps.effects, "record", metric)
    first = {"公告目录": {"count": 2, "sha256": "a"}, "回购原件": {"count": 1, "sha256": "b"},
             "回购事件": {"count": 0, "sha256": ""}}
    second = {**first, "公告目录": {"count": 2, "sha256": "different"}}
    monkeypatch.setattr(steps, "snapshot", Mock(side_effect=[first, second]))
    result = steps.idempotency(DAY)
    assert [call.args[0] for call in calls.call_args_list] == list(steps.STEPS) * 2
    assert (result["ratio"], result["matched"], result["compared"]) == (50, 1, 2)
    assert not result["tables"][0]["matched"] and not result["tables"][2]["included"]
    assert metric.call_args.args == ("scheduling", "两遍结果一致的比例", 50.0)
    assert metric.call_args.kwargs["sample_size"] == 2


def test_no_catalog_prevents_a_spurious_perfect_score(monkeypatch):
    monkeypatch.setattr(steps, "run_step", lambda *args, **kwargs: {})
    monkeypatch.setattr(steps, "snapshot", lambda day: {"公告目录": {"count": 0, "sha256": ""}})
    metric = Mock()
    monkeypatch.setattr(steps.effects, "record", metric)
    with pytest.raises(steps.StepError, match="无真实公告"):
        steps.idempotency(DAY)
    metric.assert_not_called()


def test_prepare_resumes_after_the_interrupted_step(monkeypatch, tmp_path):
    monkeypatch.setenv("SCHEDULING_ARCHIVE_DIR", str(tmp_path))
    monkeypatch.setattr(steps, "setup", lambda day: {})
    seen = []

    def run(day, step, *, slot):
        assert slot == "08:00"
        seen.append(step)
        if seen == ["catalog", "pdfs"]:
            raise steps.StepError("原件目录暂不可用")
        return {"status": "success"}

    monkeypatch.setattr(steps, "run_step", run)
    monkeypatch.setattr(steps, "snapshot", lambda day: {"公告目录": {"count": 1, "sha256": "abc"}})
    monkeypatch.setattr(steps.effects, "record", Mock())
    with pytest.raises(steps.StepError):
        steps.prepare(DAY)
    assert steps.prepare(DAY)["ratio"] == 100
    assert seen == ["catalog", "pdfs", *steps.STEPS[1:], *steps.STEPS]
    assert not list(tmp_path.glob("*.prepare"))


@pytest.fixture
def conn(monkeypatch, tmp_path):
    dsn = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("需要专用的已迁移测试库")
    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        connection.execute("SET LOCAL ROLE fw_app")
        monkeypatch.setattr(steps.db, "connect", lambda **kw: nullcontext(connection))
        monkeypatch.setenv("SCHEDULING_ARCHIVE_DIR", str(tmp_path))
        yield connection
        connection.rollback()


def insert_ann(conn, start, n=1):
    # 只在事务中创造相对窗口，避免依赖开发库已有的任何公告。
    ids = []
    for i in range(n):
        aid = f"lesson10-{uuid4()}"
        ids.append(aid)
        conn.execute("""
            INSERT INTO raw_announcements
               (announcement_id, security_code, security_name, exchange, title, topic, official_url,
                announcement_time_ms, announced_at, available_at,catalog_plate)
            VALUES (%s,'600001.SH','虚构公司','SH','回购公告','share_buyback','https://example.invalid/a.pdf',
                    %s,%s,%s,'sh')
        """, (aid, int(start.timestamp() * 1000), start, start + timedelta(days=1)))
    return ids


def test_frozen_inputs_replay_and_morning_reconciliation(conn, monkeypatch):
    day = date(2011, 7, 2)
    t = datetime(2011, 7, 2, 10, tzinfo=steps.SHANGHAI)
    insert_ann(conn, t)
    assert steps.setup(day)["catalog"] == 1
    insert_ann(conn, t, 2)
    steps.run_step(day, "catalog")
    steps.run_step(day, "catalog")
    assert steps.setup(day)["catalog"] == 1
    assert steps.available_days() == [str(day)]
    monkeypatch.setattr(steps.shutil, "which", lambda name: None)
    for slot in ("21:00", "08:00", "08:00"):
        result = steps.run_step(day, "reconcile", slot=slot)
        assert "有差额 1 组" in result["message"]
    alerts = conn.execute("SELECT detail FROM alerts WHERE dedup_key=%s",
                          (f"lesson10-reconcile-archive-{day}-sh",)).fetchall()
    assert len(alerts) == 1 and "来源 1 条，库内 3 条" in alerts[0]["detail"]


def test_pdf_download_does_not_select_neighbouring_days(conn):
    day = date(2011, 8, 20)
    low, high = steps.bounds(day)
    expected = insert_ann(conn, low) + insert_ann(conn, high - timedelta(milliseconds=1))
    insert_ann(conn, low - timedelta(milliseconds=1))
    insert_ann(conn, high)
    conn.row_factory = psycopg.rows.tuple_row
    source = Mock()
    source.archive.return_value.local_path = "pdfs/" + "c" * 64 + ".pdf"
    source.archive.return_value.sha256 = "c" * 64
    assert fetch_pdfs.fetch(conn, source, 0, "share_buyback", 20, window=(low, high)) == (2, {})
    rows = conn.execute("SELECT announcement_id FROM raw_announcements WHERE sha256=%s", ("c"*64,)).fetchall()
    assert set(expected) <= {r[0] for r in rows}


def test_live_batch_reuses_overlapping_dates_and_checks_stored_evidence(conn, monkeypatch):
    day = date(2011, 5, 10)
    t = datetime(2011, 5, 10, 16, tzinfo=steps.SHANGHAI)
    monkeypatch.setenv("SCHEDULING_LIVE", "1")
    monkeypatch.setenv("SCHEDULING_PROMPT_VERSION", "ref")
    monkeypatch.setattr(service, "require_pdf_volume", lambda: None)
    pages = ["回购金额下限为1.25亿元。"]
    monkeypatch.setattr(service, "read_pages", lambda item: pages)
    monkeypatch.setattr(runner.extraction, "announcement_pages", lambda aid: pages)

    def archived(when):
        aid = insert_ann(conn, when)[0]
        conn.execute("UPDATE raw_announcements SET sha256=%s, local_path='pdfs/fiction.pdf' "
                     "WHERE announcement_id=%s", ("a" * 64, aid))
        return aid

    def answer(value, model):
        fields = {**dict.fromkeys(FIELDS), "amount_lower": {"value": value, "quote": pages[0], "page": 1}}
        return llm.LLMResult("", "buyback", "extract", "0" * 32, data=fields, model=model)

    aid = archived(t)
    archived(t - timedelta(days=3))
    insert_ann(conn, t)  # 未归档原件
    chat = Mock(side_effect=[answer("1.25亿元", None), answer("1.25亿元", "实测模型"),
                             answer("25亿元", "实测模型")])
    monkeypatch.setattr(llm, "chat", chat)
    with pytest.raises(steps.StepError, match="缺少实际模型"):
        steps.run_step(day, "extract", mode="live")
    batch = steps.run_step(day, "extract", mode="live")["runs"][0]["run_id"]
    late = archived(t)
    next_day = day + timedelta(days=1)
    replay = steps.run_step(next_day, "extract", mode="live")["runs"]
    assert replay == [{"run_id": batch, "verified": 1, "total": 2}]
    assert steps.run_step(day, "store", mode="live")["runs"] == [
        {"run_id": batch, "stored": 1, "rejected": 1}]
    assert chat.call_count == 3
    rows = conn.execute("SELECT announcement_id, evidence, ttft_ms, reasoning_tokens, cost_usd "
                        "FROM eval_run_items WHERE run_id=%s", (batch,)).fetchall()
    assert {row["announcement_id"] for row in rows} == {aid, late}
    good = next(row for row in rows if row["announcement_id"] == aid)
    assert good["cost_usd"] is good["ttft_ms"] is good["reasoning_tokens"] is None
    assert good["evidence"]["amount_lower"]["value_start"] == pages[0].index("1.25亿元")

    # 路由变了但实际模型相同。底座保留原事件，回执须披露字段值差异。
    monkeypatch.setenv("BUYBACK_MODEL", "另一路由")
    chat.side_effect = None
    chat.return_value = llm.LLMResult("", "另一路由", "extract", "0" * 32, data=dict.fromkeys(FIELDS),
                                      model="实测模型")
    steps.run_step(day, "extract", mode="live")
    with pytest.raises(steps.StepError, match="字段值不同 1 份"):
        steps.run_step(day, "store", mode="live")
    # 同一提示词重新绑定字典后，两个已有事件的唯一键都相同，但仍是旧字典。
    dictionary.bind("ref", "ref-options", conn=conn)
    steps.run_step(day, "extract", mode="live")
    with pytest.raises(steps.StepError, match="字典版本不同 2 份"):
        steps.run_step(day, "store", mode="live")


@contextmanager
def temp_session(conn):
    # 复用测试事务时的隔离级别已固定，保留 snapshot 的其余数据库操作。
    class Session:
        def execute(self, sql, *args):
            if "SET TRANSACTION" not in sql:
                return conn.execute(sql, *args)

    yield Session()


def test_business_digests_see_all_revisions_as_app(conn, monkeypatch):
    day = date(2011, 11, 9)
    t = datetime(2011, 11, 9, 10, tzinfo=steps.SHANGHAI)
    aid = insert_ann(conn, t)[0]
    monkeypatch.setattr(steps.db, "connect", lambda: temp_session(conn))
    before = steps.snapshot(day)
    assert before["公告目录"]["count"] == 1 and before["回购事件"]["count"] == 0 and before["代码待核实"]["count"] == 0
    for version in ("v1", "v2"):
        conn.execute("""
            INSERT INTO pit_buyback_events(announcement_id,security_code,prompt_version,model,evidence)
            VALUES(%s,'600001.SH',%s,'fiction','{}')
        """, (aid, version))
    after = steps.snapshot(day)
    assert after["回购事件"]["count"] == 2 and before["回购事件"]["sha256"] != after["回购事件"]["sha256"]
    assert before["公告目录"] == after["公告目录"]
    event = conn.execute("SELECT id FROM fn_buyback_event_stored(%s,'v2','fiction')", (aid,)).fetchone()
    conn.execute("INSERT INTO buyback_event_dictionary(event_id,dictionary_version) VALUES (%s,'ref-options')",
                 (event["id"],))
    rebound = steps.snapshot(day)
    assert rebound["回购事件"]["count"] == 2
    assert rebound["回购事件"]["sha256"] != after["回购事件"]["sha256"]


def test_readiness_verifies_actual_pdf_and_rejects_missing_original(monkeypatch):
    row = {"sha256":"real-digest"}
    monkeypatch.setattr(steps, "_archive", lambda day: [row])
    verify = Mock()
    monkeypatch.setattr(steps, "_check_original", verify)
    assert steps.check_sample(DAY)["original_verified"]
    verify.assert_called_once_with(row)
    monkeypatch.setattr(steps, "_archive", lambda day: [{"sha256":None}])
    with pytest.raises(steps.StepError, match="没有"):
        steps.check_sample(DAY)
