"""第二轮告警反例。通知器使用假后端，事务用 WORKBENCH_TEST_DATABASE_URL。"""

import importlib
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import MagicMock, patch
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from backend import main
from backend.common import alerts
from scripts import notifier


def test_late_commit_with_lower_id_is_delivered_once():
    visible = [2]
    sent = []
    backend = f"http://test-{uuid4().hex}"

    def read(backend, cursor):
        return [{"id": n} for n in visible if n > cursor]

    last = notifier.poll(backend, 0, sent.append, read)
    visible = [1, 2]
    assert notifier.poll(backend, last, sent.append, read) == 2
    assert [a["id"] for a in sent] == [2, 1]


def test_page_failure_retries_only_unsent_items():
    sent = []
    backend = f"http://test-{uuid4().hex}"

    def read(backend, cursor):
        if cursor:
            raise OSError("翻页中断")
        return [{"id": 1}]

    with pytest.raises(OSError):
        notifier.poll(backend, 0, sent.append, read)
    notifier.poll(backend, 0, sent.append,
                  lambda _, cursor: [{"id": n} for n in [1, 2] if n > cursor])
    assert [a["id"] for a in sent] == [1, 2]


def test_failed_delivery_retries_after_reopening_database(tmp_path):
    state_file = tmp_path / "notifications.sqlite"
    sent = []

    def send(alert):
        if alert["id"] == 2:
            raise OSError("系统通知失败")
        sent.append(alert["id"])

    def read(_, cursor):
        return [{"id": n} for n in (1, 2) if n > cursor]

    with closing(sqlite3.connect(state_file)) as state, pytest.raises(OSError):
        notifier.poll("test", 0, send, read, state=state)
    with closing(sqlite3.connect(state_file)) as reopened:
        notifier.poll("test", 0, lambda a: sent.append(a["id"]), read, state=reopened)
    assert sent == [1, 2]


def test_http_fire_retries_when_existing_alert_is_acknowledged_before_lookup():
    conn = MagicMock()
    inserted = {"id": 3, "level": "info", "source": "t", "title": "t", "dedup_key": "k"}
    rows = iter([None, None, inserted])

    def execute(query, params=None):
        result = MagicMock()
        result.fetchone.return_value = ({"transaction_isolation": "read committed"}
                                        if "transaction_isolation" in query else next(rows))
        return result

    conn.execute.side_effect = execute
    with patch.object(alerts.db, "connect") as connect:
        connect.return_value.__enter__.return_value = conn
        response = TestClient(main.app, raise_server_exceptions=False).post(
            "/alerts", json={"level": "info", "source": "t", "title": "t", "dedup_key": "k"})
    assert response.status_code == 201
    assert response.json()["id"] == 3
    assert response.json()["created"] is True


@pytest.fixture
def db_url():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("需要专用开发数据库")
    return url


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_fire_rejects_fixed_transaction_snapshot(db_url, isolation):
    with closing(psycopg.connect(db_url, row_factory=dict_row)) as conn:
        conn.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        with pytest.raises(ValueError, match="READ COMMITTED"):
            alerts.fire("info", "test", "隔离", dedup_key="snapshot", conn=conn)


def test_blank_key_is_optional(db_url):
    with closing(psycopg.connect(db_url, row_factory=dict_row)) as conn:
        for key in ("", "   ", "\t", None):
            result = alerts.fire("info", "test", "无键", dedup_key=key, conn=conn)
            assert result["created"] and result["dedup_key"] is None


def test_constraint_exempts_existing_rows_but_rejects_new_empty_keys(db_url):
    with closing(psycopg.connect(db_url, row_factory=dict_row)) as conn:
        constraint = conn.execute("""
            SELECT convalidated FROM pg_constraint
            WHERE conrelid = 'public.alerts'::regclass AND conname = 'alerts_dedup_key_not_blank'
        """).fetchone()
        assert constraint["convalidated"] is False
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO alerts(level, source, title, dedup_key) VALUES ('info', 't', 't', '')")


def test_upgrade_keeps_a_legacy_empty_key_and_checks_future_inserts(db_url):
    migration = importlib.import_module("migrations.versions.0008_common_fix2")
    with closing(psycopg.connect(db_url)) as conn:
        conn.execute("CREATE TEMP TABLE legacy_alerts (dedup_key text)")
        conn.execute("INSERT INTO legacy_alerts VALUES ('')")
        old_check = ("ALTER TABLE legacy_alerts ADD CONSTRAINT alerts_dedup_key_not_blank "
                     "CHECK (btrim(dedup_key) <> '')")
        # 旧 DDL 在加约束时扫描旧行，审查中的空键会阻断它。
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute(old_check)
        conn.execute(old_check + " NOT VALID")

        def run_on_legacy_table(sql):
            conn.execute(sql.replace("public.alerts", "legacy_alerts"))

        with patch.object(migration.op, "execute", side_effect=run_on_legacy_table):
            migration.upgrade()
        assert conn.execute("SELECT dedup_key FROM legacy_alerts").fetchall() == [("",)]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO legacy_alerts VALUES ('')")


@pytest.mark.parametrize("commit_first", [True, False])
def test_waiter_observes_first_transaction_outcome(db_url, commit_first):
    # 复制实际触发器和表结构到独立 schema，使 COMMIT 分支可验证且不留下业务记录。
    schema = f"test_alerts_{uuid4().hex}"
    with psycopg.connect(db_url, autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {schema}")
        try:
            for table in ("alerts", "alert_acks"):
                admin.execute(f"CREATE TABLE {schema}.{table} (LIKE public.{table} INCLUDING ALL)")
            definition, = admin.execute(
                "SELECT pg_get_functiondef('public.skip_duplicate_alert()'::regprocedure)").fetchone()
            admin.execute(definition.replace("public.", schema + "."))
            admin.execute(f"CREATE TRIGGER skip_duplicate BEFORE INSERT ON {schema}.alerts "
                          f"FOR EACH ROW EXECUTE FUNCTION {schema}.skip_duplicate_alert()")
            options = {"row_factory": dict_row, "options": f"-c search_path={schema} -c statement_timeout=5000"}
            with closing(psycopg.connect(db_url, **options)) as first, \
                    closing(psycopg.connect(db_url, **options)) as second, ThreadPoolExecutor(1) as pool:
                key = schema
                created = alerts.fire("info", "test", "先开事务", dedup_key=key, conn=first)
                waiter = pool.submit(alerts.fire, "info", "test", "等待锁", dedup_key=key, conn=second)
                until = time.monotonic() + 4
                while not admin.execute("SELECT %s = ANY(pg_blocking_pids(%s))",
                                        (first.info.backend_pid, second.info.backend_pid)).fetchone()[0]:
                    assert time.monotonic() < until, "同键写入未等待首事务"
                    time.sleep(0.01)
                if commit_first:
                    first.commit()
                else:
                    first.rollback()
                row = waiter.result(timeout=5)
                assert row["created"] is (not commit_first)
                assert (row["id"] == created["id"]) is commit_first
        finally:
            admin.execute(f"DROP SCHEMA {schema} CASCADE")
