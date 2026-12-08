import hashlib
import io
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs
from urllib.request import Request

from backend.catalog.ingest import Checkpoint, Cursor, run
from backend.catalog.rules import TradingCalendar
from backend.catalog.source import Archive, CatalogSource, official_url, valid_archive

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2025, 3, 4)


def announcement(number):
    return {
        "announcementId": str(number), "secCode": "000000", "secName": "示例科技",
        "announcementTitle": "关于回购的进展" if number % 2 else "其他公告",
        "announcementTime": 1741060800123, "adjunctUrl": f"archive/{number}.pdf",
    }


class FakeSource:
    def __init__(self, ids):
        self.ids = ids
        self.calls = []

    def fetch(self, day, page):
        self.calls.append((day, page))
        offset = (page - 1) * 30
        return {
            "totalAnnouncement": len(self.ids),
            "announcements": [announcement(i) for i in self.ids[offset:offset + 30]],
        }


class FakeStore:
    def __init__(self):
        self.rows = {}
        self.fail = False

    def archives(self, ids):
        return {
            aid: Archive(self.rows[aid]["local_path"], self.rows[aid]["sha256"])
            for aid in ids if aid in self.rows and self.rows[aid]["sha256"] is not None
        }

    def commit_page(self, rows):
        if len({row["announcement_id"] for row in rows}) != len(rows):
            raise AssertionError("提交前应合并页内重复编号")
        if self.fail and self.rows:
            raise RuntimeError("模拟第二页事务失败")
        for row in rows:
            existing = self.rows.setdefault(row["announcement_id"], row)
            if existing["sha256"] is None and row["sha256"] is not None:
                existing.update(sha256=row["sha256"], local_path=row["local_path"])


class IngestTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.progress = Checkpoint(self.folder / "position.json")
        self.calendar = TradingCalendar.load(ROOT / "backend/catalog/calendar.json")
        self.store = FakeStore()
        self.source = FakeSource([*range(30), 1, 30, 30])

    def ingest(self):
        return run(DAY, DAY, "none", self.folder, self.calendar, self.source, self.store, self.progress)

    def test_resume_then_full_rerun(self):
        self.store.fail = True
        with self.assertRaises(RuntimeError):
            self.ingest()
        self.assertEqual(self.progress.load(DAY, DAY), Cursor(DAY, 2, 33))
        self.assertEqual(len(self.store.rows), 30)
        self.store.fail = False
        self.source.calls.clear()
        self.assertEqual(self.ingest(), 1)
        self.assertEqual(self.source.calls, [(DAY, 2)])
        self.assertFalse(self.progress.path.exists())
        original = self.store.rows.copy()
        self.assertEqual(len(original), 31)
        self.assertEqual(self.ingest(), 2)
        self.assertEqual(self.store.rows, original)
        self.assertEqual(original["1"]["topic"], "share_buyback")
        self.assertEqual(original["0"]["topic"], "other")
        self.assertEqual(original["1"]["announcement_time_ms"], 1741060800123)
        self.assertEqual(original["1"]["announced_at"].microsecond, 123000)

    def test_restart_after_checkpoint_write_failure(self):
        with (
            patch.object(self.progress, "save", side_effect=OSError("模拟断电")),
            self.assertRaises(OSError),
        ):
            self.ingest()
        self.assertEqual(len(self.store.rows), 30)
        self.assertEqual(self.ingest(), 2)
        self.assertEqual(len(self.store.rows), 31)

    def test_changed_total_restarts_at_first_page(self):
        self.progress.save(Cursor(DAY, 2, 34))
        with self.assertRaisesRegex(ValueError, "总数已变化"):
            self.ingest()
        self.assertEqual(self.progress.load(DAY, DAY), Cursor(DAY))
        self.assertFalse(self.store.rows)

    def test_short_page_is_not_a_successful_scan(self):
        with (
            patch.object(self.source, "fetch", return_value={"totalAnnouncement": 1, "announcements": []}),
            self.assertRaisesRegex(ValueError, "条数不符"),
        ):
            self.ingest()
        self.assertFalse(self.store.rows)

    def test_empty_day(self):
        self.source = FakeSource([])
        self.assertEqual(self.ingest(), 1)
        self.assertFalse(self.store.rows)

    def test_network_contract_and_archive_without_network(self):
        source = CatalogSource()
        payload = b"%PDF-1.7\nfake\n%%EOF\n"
        response = io.BytesIO(payload)
        response.headers = {"Content-Length": str(len(payload))}
        with patch.object(source, "open", return_value=response):
            archive = source.archive(official_url("archive/1.pdf"), self.folder)
        self.assertEqual(archive.sha256, hashlib.sha256(payload).hexdigest())
        self.assertTrue(valid_archive(self.folder, archive))
        (self.folder / archive.local_path).write_bytes(b"changed")
        self.assertFalse(valid_archive(self.folder, archive))
        with patch.object(source, "open", return_value=io.BytesIO(b"{}")) as mock_open:
            self.assertEqual(source.fetch(DAY, 2), {})
        request = mock_open.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        fields = parse_qs(request.data.decode(), keep_blank_values=True)
        self.assertEqual(set(fields), {
            "pageNum", "pageSize", "column", "tabName", "plate", "stock", "searchkey",
            "secid", "category", "trade", "seDate", "sortName", "sortType", "isHLtitle",
        })
        self.assertEqual(fields["pageNum"], ["2"])
        self.assertEqual(fields["pageSize"], ["30"])
        self.assertEqual(fields["seDate"], [f"{DAY}~{DAY}"])
        with self.assertRaises(ValueError):
            official_url("//other.invalid/x")

    def test_delay_before_each_request(self):
        source = CatalogSource()
        with (
            patch.object(source.opener, "open") as transport,
            patch("backend.catalog.source.time.sleep") as wait,
        ):
            for _ in range(3):
                source.open(Request(official_url("archive/1.pdf")))
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(len(wait.call_args_list), 3)
        self.assertTrue(all(1.0 <= call.args[0] <= 1.5 for call in wait.call_args_list))

    def test_truncated_archive_leaves_no_file(self):
        source = CatalogSource()
        response = io.BytesIO(b"%PDF-1.7")
        response.headers = {"Content-Length": "100"}
        with (
            patch.object(source, "open", return_value=response),
            self.assertRaisesRegex(ValueError, "长度"),
        ):
            source.archive(official_url("archive/1.pdf"), self.folder)
        self.assertEqual(list((self.folder / "pdfs").iterdir()), [])

    def test_buyback_archive_backfill_and_rerun(self):
        self.source = FakeSource([0, 1, 1])
        self.ingest()
        payload = b"%PDF-1.7\nfake\n%%EOF\n"
        response = io.BytesIO(payload)
        response.headers = {}
        source = CatalogSource()
        with (
            patch.object(source, "fetch", side_effect=self.source.fetch),
            patch.object(source, "open", return_value=response) as download,
        ):
            for _ in range(2):
                run(DAY, DAY, "buyback", self.folder, self.calendar, source,
                    self.store, self.progress)
        self.assertEqual(download.call_count, 1)
        self.assertIsNone(self.store.rows["0"]["sha256"])
        self.assertEqual(self.store.rows["1"]["sha256"], hashlib.sha256(payload).hexdigest())
