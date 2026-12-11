"""第九课原件盘点：相同文件只占一次空间，不把未下载或坏文件算作扫描件。"""

import hashlib
import io
import os
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from backend import main
from backend.archive import api, inventory
from backend.common import db


def test_fresh_checksum_and_no_future_sample(monkeypatch):
    data = b"example PDF bytes"
    digest = hashlib.sha256(data).hexdigest()
    conn = MagicMock()
    rows = [
        {"announcement_id": "sample", "sha256": digest},
        {"announcement_id": "changed", "sha256": "0" * 64},
    ]
    conn.execute.return_value.fetchall.return_value = rows
    monkeypatch.setattr(api.db, "session", lambda ctx: nullcontext(conn))
    monkeypatch.setattr(api, "open_original", lambda item: nullcontext(io.BytesIO(data)))
    client = TestClient(main.app)
    assert (
        client.post("/archive/verify", headers={"X-Workbench-As-Of": "2024-01-01"}).status_code
        == 409
    )
    assert not conn.execute.called
    result = client.post("/archive/verify?count=2").json()
    assert (result["matches"], result["total"], result["percent"]) == (1, 2, 50)
    assert result["items"][1]["detail"] == "校验码不同"
    assert "归档校验码一致率" in conn.execute.call_args.args[1]


@pytest.mark.parametrize(("text", "expected"), [("有字", True), ("\n\x0c", False)])
def test_text_on_later_page_counts_as_text(tmp_path, monkeypatch, text, expected):
    f = tmp_path / "fictional"
    f.write_bytes(b"fictional pages")
    monkeypatch.setattr(inventory, "open_original", lambda item: f.open("rb"))

    def convert(args, **kwargs):
        return MagicMock(returncode=0, stdout=("" if "-f" in args else text).encode())

    monkeypatch.setattr(inventory.subprocess, "run", convert)
    assert inventory.inspect({"sha256": hashlib.sha256(f.read_bytes()).hexdigest()}) == (
        f.stat().st_size,
        expected,
    )
    with pytest.raises(ValueError, match="校验码"):
        inventory.inspect({"sha256": "0" * 64})


def test_inventory_by_year_and_failure_replay_in_database():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("未指定测试库")
    tag = uuid4().hex
    sha = hashlib.sha256(tag.encode()).hexdigest()
    with psycopg.connect(url, row_factory=dict_row) as conn:
        try:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            conn.execute("SET LOCAL ROLE fw_app")
            # 两次盘点用同一快照与时点，包含本事务将插入的 clock_timestamp() 记录。
            db.apply_context(conn, role="research", as_of=datetime.now(UTC) + timedelta(minutes=1))

            # 在已有库和空库均可运行；用同一事务内的增量断言。
            def year():
                years = api.overview(conn, 0)["years"]
                return next((r for r in years if r["year"] == 2024), {})

            before = year()
            for suffix in ("a", "b", "c"):
                conn.execute(
                    """INSERT INTO raw_announcements (
                    announcement_id,security_code,security_name,exchange,title,topic,official_url,
                    announced_at,announcement_time_ms,available_at,sha256,local_path)
                    VALUES(%s,'000000.SZ','示例科技','SZ','回购','share_buyback','https://example.invalid/a',
                    '2024-01-08 14:00+08',1704693600000,'2024-01-08 15:00+08',%s,%s)""",
                    (
                        tag + suffix,
                        sha if suffix != "c" else None,
                        "2024/" + sha + ".pdf" if suffix != "c" else None,
                    ),
                )
            conn.execute(
                """INSERT INTO archive_inventory(archive_year,sha256,bytes,has_text)
                            VALUES(2024,%s,123,false)""",
                (sha,),
            )
            conn.execute(
                "INSERT INTO archive_download_failures(announcement_id,reason) VALUES(%s,'HTTP 410')",
                (tag + "c",),
            )
            after = year()
            assert after["bytes"] - (before.get("bytes") or 0) == 123
            assert after["scanned"] - before.get("scanned", 0) == 2
            failures = api.overview(conn, 0)["failures"]
            assert any(f["announcement_id"] == tag + "c" for f in failures)
            db.apply_context(conn, role="research", as_of=datetime(2024, 2, 1, tzinfo=UTC))
            assert year()["bytes"] is None
            assert not any(
                f["announcement_id"] == tag + "c" for f in api.overview(conn, 0)["failures"]
            )
        finally:
            conn.rollback()


def test_logged_day_requires_matching_final_total_and_excludes_unfinished_runs():
    from backend.archive.catalog_audit import single_day_rechecks

    day = "2024-01-08 登记 10 个编号耗时 0.00 秒，核对并写审计耗时 0.00 秒"
    plus = "2024-01-08 sh 应有 6 条，实有 5 条，差额 1 条，已记审计"
    minus = "2024-01-08 sz 应有 4 条，实有 5 条，差额 -1 条，已记审计"
    logs = [day, plus, minus, "本段有差额 1 天，各板块绝对差额合计 2 条", day]
    assert single_day_rechecks(logs) == {"2024-01-08": {"sh": 1, "sz": -1}}
    with pytest.raises(ValueError):
        single_day_rechecks([day, plus, "本段有差额 0 天，各板块绝对差额合计 0 条"])
