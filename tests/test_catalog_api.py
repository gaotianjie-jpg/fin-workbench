"""公告目录接口的离线测试：筛选条件怎么拼、回放怎么限、原件读不了怎么报。数据库用替身。"""

import io
import unittest
from contextlib import contextmanager
from datetime import date
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from backend import main
from backend.catalog import api
from backend.extraction.pages import OriginalUnavailable

ROW = {
    "announcement_id": "demo-1", "security_code": "000000.SZ", "security_name": "示例科技",
    "exchange": "SZ", "code_needs_review": False, "title": "关于回购股份方案的公告",
    "topic": "share_buyback", "official_url": "https://example.invalid/demo-1.PDF",
    "published_at": "2025-03-04T10:00:00+08:00", "announcement_time_known": True,
    "available_at": "2025-03-04T15:00:00+08:00", "has_original": True,
}


class CatalogApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.conn = MagicMock()
        self.contexts = []

        @contextmanager
        def session(ctx):
            self.contexts.append(ctx)
            yield self.conn

        patcher = patch.object(api.db, "session", session)
        patcher.start()
        self.addCleanup(patcher.stop)

    def query(self, index=0):
        sql, values = self.conn.execute.call_args_list[index].args
        return " ".join(sql.split()), values

    def test_default_listing_is_unchanged(self):
        self.conn.execute.return_value.fetchall.return_value = [dict(ROW, announcement_id=str(n)) for n in range(31)]
        body = self.client.get("/announcements").json()
        self.assertEqual((len(body["items"]), body["has_more"], body["offset"]), (30, True, 0))
        self.assertNotIn("total", body)
        sql, values = self.query()
        self.assertNotIn("WHERE", sql)
        self.assertIn("ORDER BY announced_at DESC, announcement_id DESC", sql)
        self.assertEqual(values, {"limit": 31, "offset": 0})
        self.assertFalse(self.contexts[0].replaying)

    def test_filters_are_bound_parameters(self):
        self.conn.execute.return_value.fetchall.return_value = [ROW]
        self.conn.execute.return_value.fetchone.return_value = {"n": 1}
        response = self.client.get("/announcements", params={
            "topic": "share_buyback", "has_original": "true", "security_code": "000000",
            "start": "2025-01-01", "end": "2025-12-31", "q": "100%_方案", "count": "true",
            "limit": 5, "offset": 10})
        self.assertEqual(response.json()["total"], 1)
        sql, values = self.query()
        for piece in ("topic = %(topic)s", "sha256 IS NOT NULL", "security_code LIKE %(code_prefix)s",
                      ">= %(start)s", "<= %(end)s", "title ILIKE %(q)s"):
            self.assertIn(piece, sql)
        self.assertEqual(values, {
            "limit": 6, "offset": 10, "topic": "share_buyback", "code": "000000",
            "code_prefix": "000000.%", "start": date(2025, 1, 1), "end": date(2025, 12, 31),
            "q": "%100\\%\\_方案%"})
        self.assertIn("count(*)", self.query(1)[0])
        self.client.get("/announcements?has_original=false")
        self.assertIn("sha256 IS NULL", self.query(2)[0])
        self.assertEqual(self.client.get("/announcements?start=notadate").status_code, 422)

    def test_replay_only_shows_what_was_available_then(self):
        self.conn.execute.return_value.fetchall.return_value = []
        self.client.get("/announcements", headers={"X-Workbench-As-Of": "2025-03-04"})
        self.assertIn("WHERE available_at <= app_as_of()", self.query()[0])
        self.assertEqual(self.contexts[0].as_of.isoformat(), "2025-03-04T15:00:00+08:00")
        self.conn.execute.return_value.fetchone.return_value = None
        response = self.client.get("/announcements/demo-1", headers={"X-Workbench-As-Of": "2025-03-04"})
        self.assertEqual(response.status_code, 404)
        self.assertIn("回放时点还看不到", response.json()["detail"])
        self.assertIn("NOT app_is_replay() OR available_at <= app_as_of()", self.query(1)[0])

    def test_detail_says_whether_archived(self):
        row = dict(ROW, local_path="2025/x.pdf", sha256="a" * 64, announcement_time_ms=1741053600000,
                   catalog_plate="sz", ingested_at="2025-03-04T10:05:00+08:00")
        self.conn.execute.return_value.fetchone.return_value = row
        body = self.client.get("/announcements/demo-1").json()
        self.assertTrue(body["archived"])
        self.assertEqual(body["sha256"], "a" * 64)
        self.assertNotIn("local_path", body)
        self.conn.execute.return_value.fetchone.return_value = None
        self.assertEqual(self.client.get("/announcements/none").status_code, 404)

    def test_pdf_streams_original_and_reports_missing_drive(self):
        row = dict(ROW, local_path="2025/x.pdf", sha256="a" * 64, announcement_time_ms=1741053600000)
        self.conn.execute.return_value.fetchone.return_value = dict(row)

        @contextmanager
        def opened(item):
            yield io.BytesIO(b"%PDF-1.7 demo")

        with patch.object(api, "open_original", opened):
            response = self.client.get("/announcements/demo-1/pdf")
        self.assertEqual((response.status_code, response.content), (200, b"%PDF-1.7 demo"))
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertIn("inline", response.headers["content-disposition"])
        # 同一个地址在不同回放时点该不该给是会变的，浏览器不许留着复用。
        self.assertEqual(response.headers["cache-control"], "no-store")
        with patch.object(api, "open_original", opened):
            ranged = self.client.get("/announcements/demo-1/pdf", headers={"Range": "bytes=0-3"})
        self.assertEqual((ranged.status_code, ranged.content), (200, response.content))
        self.assertNotIn("content-range", ranged.headers)

        @contextmanager
        def missing(item):
            raise OriginalUnavailable(503, "请插上 Lexar 外置盘")
            yield

        self.conn.execute.return_value.fetchone.return_value = dict(row)
        with patch.object(api, "open_original", missing):
            response = self.client.get("/announcements/demo-1/pdf")
        self.assertEqual((response.status_code, response.json()["detail"]), (503, "请插上 Lexar 外置盘"))

    def test_pages_are_the_same_text_extraction_checks_against(self):
        self.conn.execute.return_value.fetchone.return_value = dict(ROW, sha256="a" * 64)
        with patch.object(api, "read_pages", return_value=["第一页", "第二页"]) as read:
            body = self.client.get("/announcements/demo-1/pages").json()
        self.assertEqual(body, {"announcement_id": "demo-1", "count": 2, "pages": [
            {"page": 1, "text": "第一页"}, {"page": 2, "text": "第二页"}]})
        read.assert_called_once()
        with patch.object(api, "read_pages", return_value=["第一页"]):
            self.assertEqual(self.client.get("/announcements/demo-1/pages").headers["cache-control"], "no-store")
        with patch.object(api, "read_pages", side_effect=OriginalUnavailable(409, "此公告尚未归档原件")):
            self.assertEqual(self.client.get("/announcements/demo-1/pages").status_code, 409)
