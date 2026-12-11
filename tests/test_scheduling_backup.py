"""备份操作和逐行比对的离线测试，以及使用 5505 同款 PostgreSQL 的事务级核对。"""

import hashlib
import json
import os
from contextlib import contextmanager
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.scheduling import backup, backup_worker


def test_equal_counts_with_replacements_and_duplicates():
    a, b, c = (hashlib.sha256(bytes([i])).digest() for i in range(3))
    row = backup._compare(iter(sorted([a, a, b])), iter(sorted([a, b, c])))
    assert row["before"] == row["after"] == 3
    assert row["lost_rows"] == row["extra_rows"] == 1
    assert not row["identical"] and row["sha256_before"] != row["sha256_after"]


def test_dump_uses_exported_snapshot_and_rejects_missing_restore_table(tmp_path, monkeypatch):
    fake = MagicMock()
    fake.execute.return_value.fetchone.return_value = {"id": "snap-1"}
    tables = [{"name": "sample", "schema": "public"}, {"name": "empty", "schema": "public"}]
    rows = [b"a" * 32, b"a" * 32]
    in_snapshot = []

    @contextmanager
    def snapshot(*args):
        in_snapshot.append(True)
        try:
            yield fake
        finally:
            in_snapshot.pop()

    def dump(source, database, tool, args, stream):
        assert in_snapshot and args[-2:] == ["--snapshot", "snap-1"]
        stream.write(b"PGDMP")

    monkeypatch.setattr(backup, "_snapshot", snapshot)
    monkeypatch.setattr(backup, "_pgtool", dump)
    monkeypatch.setattr(backup, "_tables", lambda conn: tables)
    monkeypatch.setattr(backup, "_sequences", lambda conn: [{"schemaname": "public", "sequencename": "sample_id_seq"}])
    monkeypatch.setattr(backup, "_row_hashes", lambda conn, t: iter(rows if t == tables[0] else ()))
    state = {}
    backup._dump_snapshot("local", tmp_path, state)
    assert state["complete"] and state["bytes"] == 5
    assert state["sequence_names"] == ["public.sample_id_seq"]
    assert state["tables"]["public.sample"]["count"] == 2
    tables.pop()
    result = backup._verify("local", "drill", tmp_path, state)
    assert result["public.sample"]["identical"] and not result["public.empty"]["identical"]


def test_drop_requires_matching_database_oid_and_marker(tmp_path):
    admin = MagicMock()
    state = {"backup_id": str(uuid4()), "drill_oid": 42}
    for row in [{"oid": 42, "tag": None}, {"oid": 41, "tag": "fw-lesson-10:" + state["backup_id"]}]:
        admin.execute.return_value.fetchone.return_value = row
        with pytest.raises(backup.DrillError, match="同名"):
            backup._drop_drill(admin, state)
    assert all("DROP DATABASE" not in str(x) for x in admin.execute.call_args_list)
    (tmp_path / "other.dump").touch()
    with pytest.raises(backup.DrillError, match="其他文件"):
        backup._clean(admin, tmp_path, state)
    assert (tmp_path / "other.dump").exists()


def test_restore_is_restore_delete_restore_verify_then_metric(monkeypatch):
    observed = []
    monkeypatch.setattr(backup, "_drop_drill", lambda *a: observed.append("drop"))
    monkeypatch.setattr(backup, "_restore_once", lambda *a: observed.append("restore"))
    sequences = iter([{"sample.id": {"last_value": 1, "is_called": False}},
                      {"sample.id": {"last_value": 1, "is_called": True}}])
    monkeypatch.setattr(backup, "_sequence_states", lambda *a: next(sequences))

    def verify(*args):
        observed.append("verify")
        return {"public.sample": {"identical": False, "extra_rows": 1, "lost_rows": 2}}

    records = []
    monkeypatch.setattr(backup, "_verify", verify)
    monkeypatch.setattr(backup.effects, "record", lambda *args, **kw: records.append((args, kw)))
    state = {"backup_id": str(uuid4()), "complete": True, "bytes": 10, "sequence_names": ["sample.id", "sample.gone"]}
    row = backup._drill(MagicMock(), "local", None, state)
    assert observed == ["drop", "restore", "drop", "restore", "verify"]
    assert row["lost_rows"] == 2 and row["extra_rows"] == 1 and not row["identical"]
    assert row["sequence_mismatches"] == ["sample.gone", "sample.id"] and row["sequences_checked"] == 2
    assert [(r[0][1], r[0][2]) for r in records] == [
        ("恢复用时", row["restore_seconds"]), ("恢复丢失行数", 2)
    ]
    assert all(r[1]["lesson"] == 10 for r in records)


def test_clean_only_owned_objects(tmp_path, monkeypatch):
    root = tmp_path / "lesson-10"
    root.mkdir()
    (root / "workbench.dump").write_bytes(b"lesson")
    (root / backup.MANIFEST).write_text("{}")
    sibling = tmp_path / "other.dump"
    sibling.write_bytes(b"unrelated")
    dropped = []
    monkeypatch.setattr(backup, "_drop_drill", lambda *a: dropped.append(True))
    assert backup._clean(None, root, {})["cleaned"] and dropped
    assert not root.exists() and sibling.exists()


def test_worker_dispatches_fixed_action_only(tmp_path, monkeypatch):
    performed = []
    monkeypatch.setattr(backup_worker, "run_action", lambda action: performed.append(action) or {})
    for action in [*backup.ACTIONS, "drop-database"]:
        key = uuid4().hex
        path = tmp_path / (key + ".request")
        path.write_text(json.dumps({"action": action, "database": "workbench"}))
        backup_worker._consume(path)
        response = json.loads(path.with_suffix(".result").read_text())
        assert ("result" in response) == (action in backup.ACTIONS)
    assert performed == list(backup.ACTIONS)


def test_content_hashes_real_pg_rollback():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("请设置 WORKBENCH_TEST_DATABASE_URL")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        try:
            # 临时表无需改动既有业务数据；和正式核对走同一条服务端游标与 JSON 编码路径。
            conn.execute("CREATE TEMP TABLE b10_sample(n int, tag text)")
            conn.execute("GRANT SELECT, INSERT, UPDATE ON b10_sample TO fw_app")
            conn.execute("SET LOCAL ROLE fw_app")
            conn.execute("INSERT INTO b10_sample VALUES(1, '样例'), (1, '样例'), (2, NULL)")
            schema = conn.execute("SELECT pg_my_temp_schema()::regnamespace::text AS n").fetchone()["n"]
            table = {"schema": schema, "name": "b10_sample"}
            first = list(backup._row_hashes(conn, table))
            conn.execute("UPDATE b10_sample SET tag='改后' WHERE n=2")
            diff = backup._compare(iter(first), backup._row_hashes(conn, table))
            assert diff["before"] == diff["after"] == 3
            assert diff["lost_rows"] == diff["extra_rows"] == 1
        finally:
            conn.rollback()


def test_worker_renews_readiness_before_result_and_supports_next_action(tmp_path, monkeypatch):
    heartbeat = tmp_path / "worker.ready"
    heartbeat.touch()

    def slow_operation(action):
        # 复现刚跑完的动作超过就绪有效期；发布结果前应续写就绪时间。
        os.utime(heartbeat, (0, 0))
        return {"action": action}

    monkeypatch.setattr(backup_worker, "run_action", slow_operation)

    def advance_worker(_):
        for path in tmp_path.glob("*.request"):
            backup_worker._consume(path)

    monkeypatch.setattr(backup.time, "sleep", advance_worker)
    for action in ("restore-drill", "backup-clean"):
        assert backup._submit(tmp_path, action) == {"action": action}
    assert list(tmp_path.glob("*.active")) == [] and list(tmp_path.glob("*.result")) == []
