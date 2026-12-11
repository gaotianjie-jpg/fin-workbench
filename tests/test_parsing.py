"""两款解析适配器、逐格计分与实际数据库的课堂操作。"""

import contextlib
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.common import db
from backend.main import app
from backend.parsing.adapters import docling_document, pdfplumber_document
from backend.parsing.service import VERSIONS, compare, load_gold, snapshot


def test_correct_cells_preserve_numbers_merged_and_missing():
    gold = {"rows": [["科\n目", None, "合计"], ["10.02", "", "3 4"]]}
    table = {"rows": [["科目", "重读", "合计"], ["10.2", ""]], "unit": "", "headers": []}
    result = compare(gold, table)
    assert (result["correct"], result["cells"], result["extra"]) == (3, 5, 1)
    assert result["grid"][1][2]["missing"]
    assert not result["grid"][1][0]["match"]
    assert compare(gold, None)["correct"] == 0


@pytest.mark.parametrize("new_table", [False, True])
def test_pdfplumber_keeps_cross_page_grid_and_inherits_compatible_headers_and_unit(new_table):
    def page(num, top, bottom, rows, lines):
        p = MagicMock(width=600, height=800, page_number=num)
        t = MagicMock(
            bbox=[40, top, 250, bottom], cells=[[40, top, 120, bottom], [120, top, 250, bottom]]
        )
        t.extract.return_value = rows
        p.find_tables.return_value = [t]
        p.filter.return_value.extract_text_lines.return_value = lines
        return p

    first = page(
        1,
        600,
        720,
        [["项目", "回购前", None], [None, "股数", "比例"]],
        [{"text": "单位：万元", "x0": 40, "top": 580, "x1": 90, "bottom": 597}],
    )
    incoming = [["合计", "6", "6%"]]
    dated_headers = ["财务指标", "2024年9月30日/2024年1-9月", "2023年12月31日/2023年度"]
    if new_table:
        incoming.insert(0, dated_headers)
    second = page(2, 60, 120, incoming, [])
    with patch("pdfplumber.open") as opener:
        opener.return_value.__enter__.return_value.pages = [first, second]
        parsed = pdfplumber_document(None)
    continued = parsed["pages"][1]["blocks"][0]
    if new_table:
        assert "continued_from" not in continued
        assert continued["headers"] == dated_headers
        assert continued["unit"] == ""
        return
    assert continued["continued_from"] == {"page": 1, "table": 1}
    assert (continued["headers"], continued["unit"], continued["rows"]) == (
        ["项目", "回购前", None, None, "股数", "比例"],
        "单位：万元",
        incoming,
    )


def test_docling_preserves_header_merge_bounding_box_and_pages():
    box = MagicMock()
    box.to_top_left_origin.return_value = SimpleNamespace(l=20, t=30, r=170, b=90)
    prov = [SimpleNamespace(page_no=p, bbox=box) for p in (1, 2)]
    cells = [
        SimpleNamespace(
            start_row_offset_idx=0, start_col_offset_idx=0, column_header=True, text="项目"
        ),
        SimpleNamespace(
            start_row_offset_idx=1, start_col_offset_idx=1, column_header=False, text="6"
        ),
    ]
    item = SimpleNamespace(
        label=SimpleNamespace(value="table"),
        prov=prov,
        data=SimpleNamespace(num_cols=2, num_rows=2, table_cells=cells),
    )
    page = SimpleNamespace(size=SimpleNamespace(width=200, height=300))
    document = SimpleNamespace(pages={1: page, 2: page}, iterate_items=lambda: [(item, 0)])
    result = docling_document(document)
    table = result["pages"][0]["blocks"][0]
    assert (table["source_pages"], table["headers"], table["bbox"]) == (
        [1, 2],
        ["项目", None],
        [20, 30, 170, 90],
    )
    assert table["rows"] == [["项目", None], [None, "6"]]
    assert result["pages"][1]["blocks"] == []
    box.to_top_left_origin.assert_called_once_with(300)


def test_unprepared_metrics_do_not_emit_zero_and_replay_cannot_write():
    client = TestClient(app)
    for path, body in [("/parsing/choice", {"engine": "docling"}), ("/parsing/metrics", {})]:
        resp = client.post(path, json=body, headers={"X-Workbench-As-Of": "2025-01-03"})
        assert resp.status_code == 409
    assert client.post("/parsing/choice", json={"engine": "未知"}).status_code == 422


@pytest.fixture
def conn():
    url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("需要已迁移的专用测试库")
    with psycopg.connect(url, row_factory=dict_row) as connection:
        try:
            connection.execute("SET LOCAL ROLE fw_app")
            yield connection
        finally:
            connection.rollback()


def test_real_page_compare_export_choice_and_record_with_replay(conn):
    client = TestClient(app)
    unique = uuid4().hex
    sha = unique * 2
    stamp = datetime(2024, 6, 7, 7, tzinfo=UTC)
    conn.execute(
        """
        INSERT INTO raw_announcements(announcement_id,security_code,security_name,exchange,title,topic,
           official_url,announced_at,announcement_time_ms,available_at,sha256,local_path)
        VALUES (%s,'000000.SZ','示例科技','SZ','股份回购','share_buyback','https://example.invalid/',
            %s,%s,%s,%s,%s)
    """,
        (unique, stamp, int(stamp.timestamp()) * 1000, stamp, sha, f"2024/{sha}.pdf"),
    )
    gold = {
        "tables": [
            {
                "announcement_id": unique,
                "sha256": sha,
                "page": 1,
                "table": 1,
                "rows": [["项目", ""], ["甲", "100.01"]],
            }
        ]
    }
    with patch("backend.parsing.api.db.session", lambda ctx: contextlib.nullcontext(conn)):
        available = client.get("/parsing", params={"announcement_id": unique})
        assert available.status_code == 200 and available.json()["details"] == []
    assert load_gold(conn, gold) == load_gold(conn, gold)
    # 默认事务时刻早于本事务内新添的快照；模拟下一请求的时点。
    db.apply_context(conn, as_of=datetime.now(UTC) + timedelta(minutes=2))
    assert snapshot(conn)["metrics"]["docling"]["accuracy"] is None
    historical_at = conn.execute(
        """
        INSERT INTO parser_results(sha256,engine,version,document,elapsed_seconds)
        VALUES (%s,'pdfplumber','测试旧版','{"pages":[{"page":1,"blocks":[]}]}',1)
        RETURNING created_at
    """,
        (sha,),
    ).fetchone()["created_at"]
    for engine, elapsed in [("pdfplumber", 0.2), ("docling", 3.2)]:
        rows = [["项目", ""], ["甲", "100.01" if engine == "pdfplumber" else "100.10"]]
        document = {
            "pages": [
                {
                    "page": 1,
                    "blocks": [
                        {"type": "table", "table": 1, "headers": rows[0], "rows": rows, "unit": ""}
                    ],
                },
                {"page": 2, "blocks": []},
            ]
        }
        conn.execute(
            """
            INSERT INTO parser_results(sha256,engine,version,document,elapsed_seconds)
            VALUES (%s,%s,%s,%s,%s)
        """,
            (sha, engine, VERSIONS[engine], Jsonb(document), elapsed),
        )
    with patch("backend.parsing.api.db.session", lambda ctx: contextlib.nullcontext(conn)):
        result = client.get("/parsing", params={"announcement_id": unique}).json()
        assert result["samples"][0]["announcement_id"] == unique
        assert result["details"][0]["docling"]["grid"][1][1]["match"] is False
        assert (
            client.post("/parsing/choice", json={"engine": "docling"}).json()["engine"] == "docling"
        )
        report = client.get("/parsing/report")
        assert "attachment" in report.headers["content-disposition"]
        assert "默认解析器为 Docling" in report.text and "75.00%" in report.text
        measured = client.post("/parsing/metrics").json()
        assert measured["pdfplumber"]["seconds_per_page"] == 0.1
        assert measured["docling"]["accuracy"] == 75
        assert (
            conn.execute(
                """
            SELECT count(*) AS n FROM effect_metrics
            WHERE lesson=9 AND stage='parse' AND note=%s
        """,
                (f"表格金标 {result['gold_version']}",),
            ).fetchone()["n"]
            == 4
        )
        db.apply_context(conn, as_of=historical_at)
        previous = client.get("/parsing", params={"announcement_id": unique}).json()
        assert previous["metrics"]["pdfplumber"]["version"] == "测试旧版"
        assert previous["metrics"]["docling"]["accuracy"] is None
        db.apply_context(conn, as_of=stamp - timedelta(days=1))
        invisible = client.get("/parsing", params={"announcement_id": unique})
        missing = client.get("/parsing", params={"announcement_id": "缺少的样本"})
        assert invisible.status_code == missing.status_code == 404
        assert invisible.json() == missing.json()
        old = client.get("/parsing").json()
        assert old["samples"] == old["details"] == []
        assert client.get("/parsing/report").text.count("未测齐") == 4
