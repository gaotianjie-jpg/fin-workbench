import hashlib
import io
import json
import os
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs
from urllib.request import Request

from backend.catalog.ingest import Checkpoint, run
from backend.catalog.pdf_volume import MARKER, SIGNATURE, open_pdf_root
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

    def fetch(self, day, page, *, plate="sz", order="asc", category="", trade="", sort_name="time", **options):
        self.calls.append((day, plate, order, page))
        ids = self.ids if plate == "sz" else []
        if order == "desc":
            ids = ids[::-1]
        offset = (page - 1) * 30
        return {
            "totalAnnouncement": len(ids),
            "announcements": [announcement(i) for i in ids[offset:offset + 30]],
        }


class FakeStore:
    def __init__(self):
        self.rows = {}
        self.fail = False
        self.audits = {}

    def day_ids(self, day):
        return {aid for aid, row in self.rows.items() if row["announced_at"].date() == day}

    def finish_day(self, day, expected, fetched_ids):
        stored = self.day_ids(day)
        missing = set.union(*fetched_ids.values()) - stored
        if missing:
            raise ValueError(f"数据库不同公告编号缺 {len(missing)} 条")
        differences = {
            plate: total - sum(self.rows[aid]["catalog_plate"] == plate for aid in stored)
            for plate, total in expected.items()
        }
        self.audits[day] = differences
        return differences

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
        self.source = FakeSource(list(range(31)))

    def ingest(self):
        return run(DAY, DAY, "none", self.folder, self.calendar, self.source, self.store, self.progress)

    def test_capped_source_is_complete_without_page_101(self):
        # 老接口超页仍返回 30 条；整页倍数能让老采集器以为全日完成。
        class CappedSource:
            def __init__(self):
                self.pages = []

            def fetch(self, day, page, *, plate="", order="asc", category="", trade="", sort_name="time"):
                self.pages.append(page)
                ids = range(3030) if plate in ("", "sz") else range(0)
                if order == "desc":
                    ids = ids[::-1]
                start = 0 if page > 100 else (page - 1) * 30
                return {"totalAnnouncement": len(ids),
                        "announcements": [announcement(i) for i in ids[start:start + 30]]}

        self.source = CappedSource()
        self.ingest()
        self.assertEqual(len(self.store.rows), 3030)
        self.assertLessEqual(max(self.source.pages), 100)

    def test_resume_then_full_rerun(self):
        self.store.fail = True
        with self.assertRaises(RuntimeError):
            self.ingest()
        self.assertTrue(self.progress.path.exists())
        self.assertEqual(len(self.store.rows), 30)
        self.store.fail = False
        self.source.calls.clear()
        self.assertEqual(self.ingest(), 2)
        self.assertNotIn((DAY, "sz", "asc", 2), self.source.calls)
        self.assertFalse(self.progress.path.exists())
        original = self.store.rows.copy()
        self.assertEqual(len(original), 31)
        self.assertEqual(self.ingest(), 2)
        self.assertEqual(self.store.rows, original)
        self.assertEqual(original["1"]["topic"], "share_buyback")
        self.assertEqual(original["0"]["topic"], "other")
        self.assertEqual(original["1"]["announcement_time_ms"], 1741060800123)
        self.assertEqual(original["1"]["announced_at"].microsecond, 123000)

    def test_legacy_checkpoint_restarts_entire_requested_range(self):
        self.progress.legacy_path.write_text(json.dumps({"day": "2025-03-05", "page": 121, "total": 3603}))
        with (
            patch.object(self.source, "fetch", side_effect=RuntimeError("模拟网络中断")) as fetch,
            self.assertRaisesRegex(RuntimeError, "模拟网络中断"),
        ):
            run(DAY, date(2025, 3, 5), "none", self.folder, self.calendar,
                self.source, self.store, self.progress)
        self.assertEqual(fetch.call_args.args, (DAY, 1))
        self.assertTrue(self.progress.path.exists())
        self.assertFalse(self.progress.legacy_path.exists())

    def test_changed_total_discards_old_pages_and_retries_same_day(self):
        self.store.fail = True
        with self.assertRaises(RuntimeError):
            self.ingest()
        self.store.fail = False
        self.source.ids.append(31)
        with self.assertRaisesRegex(ValueError, "总数已变化"):
            self.ingest()
        self.assertTrue(self.progress.path.exists())
        self.assertEqual(self.ingest(), 2)
        self.assertEqual(len(self.store.rows), 32)

    def test_duplicate_entries_are_committed_audited_and_repaired(self):
        self.source.ids = [*range(30), 1, 30, 30]
        self.ingest()
        self.assertEqual(self.store.audits[DAY], {"sh": 0, "sz": 2, "bj": 0})
        self.assertFalse(self.progress.path.exists())
        self.assertEqual(len(self.store.rows), 31)
        self.source.ids = list(range(33))
        self.ingest()
        self.assertEqual(len(self.store.rows), 33)
        self.assertEqual(self.store.audits[DAY]["sz"], 0)

    def test_database_count_mismatch_keeps_checkpoint(self):
        with (
            patch.object(self.store, "day_ids", return_value={str(i) for i in range(30)}),
            self.assertRaisesRegex(ValueError, "数据库不同公告编号.*缺 1 条"),
        ):
            self.ingest()
        self.assertTrue(self.progress.path.exists())

    def test_equal_count_with_different_database_ids_is_rejected(self):
        with (
            patch.object(self.store, "day_ids", return_value={str(i) for i in range(1, 32)}),
            self.assertRaisesRegex(ValueError, "数据库不同公告编号缺 1 条"),
        ):
            self.ingest()
        self.assertTrue(self.progress.path.exists())

    def test_over_6000_splits_subplate_industry_and_category(self):
        calls = []

        def fetch(day, page, *, plate, trade="", category="", order="asc", sort_name="time", hours=None):
            calls.append((plate, trade, category, page))
            ids = {"sz": range(6300), "szmb": range(6201), "szcy": range(6201, 6300)}.get(plate, [])
            if trade:
                ids = range(6200) if plate == "szmb" and trade == "制造业" else []
            if category:
                ids = range(2900, 3400) if trade == "制造业" and category == "category_zj_szsh" else []
            if order == "desc":
                ids = ids[::-1]
            start = (page - 1) * 30
            return {"totalAnnouncement": len(ids),
                    "announcements": [announcement(i) for i in ids[start:start + 30]]}

        with patch.object(self.source, "fetch", side_effect=fetch):
            self.ingest()
        self.assertEqual(len(self.store.rows), 6300)
        self.assertIn(("szmb", "制造业", "category_zj_szsh", 1), calls)
        self.assertLessEqual(max(q[-1] for q in calls), 100)

    def test_uncertified_split_writes_audit_and_continues(self):
        # 首日子过滤条件均无效，正反各见30条；第二日是完整的空目录。
        def fetch(day, page, *, plate, order="asc", **options):
            ids = list(range(65)) if plate in ("sz", "szmb", "szcy") and day == DAY else []
            if order == "desc":
                ids.reverse()
            return {"totalAnnouncement": len(ids), "announcements": [announcement(i) for i in ids[:30]]}

        last = date(2025, 3, 5)
        with (
            patch("backend.catalog.ingest.MAX_PAGES", 1),
            patch.object(self.source, "fetch", side_effect=fetch),
            patch("builtins.print") as output,
        ):
            run(DAY, last, "none", self.folder, self.calendar, self.source, self.store, self.progress)
        self.assertFalse(self.progress.path.exists())
        self.assertEqual(len(self.store.rows), 60)
        self.assertEqual(self.store.audits[DAY]["sz"], 5)
        self.assertEqual(self.store.audits[last], {"sh": 0, "sz": 0, "bj": 0})
        output.assert_any_call("本段有差额 1 天，各板块绝对差额合计 5 条", flush=True)

    def test_code_order_fills_tied_time_order(self):
        # 模拟同一时刻内，接口正倒两个方向返回相同的首页。
        def fetch(day, page, *, plate, order="asc", sort_name="time", **options):
            ids = list(range(55)) if plate == "sz" else []
            if sort_name == "code" and order == "desc":
                ids.reverse()
            return {"totalAnnouncement": len(ids), "announcements": [announcement(i) for i in ids[:30]]}

        with patch("backend.catalog.ingest.MAX_PAGES", 1), patch.object(self.source, "fetch", side_effect=fetch):
            self.ingest()
        self.assertEqual(len(self.store.rows), 55)

    def test_certified_subplate_and_time_splits_avoid_parent_traversal(self):
        calls = []

        def fetch(day, page, *, plate, trade="", hours=None, order="asc", **options):
            calls.append((plate, trade, hours, order, page))
            ids = list({"sz": range(125), "szmb": range(70), "szcy": range(70, 125)}.get(plate, []))
            if trade:
                ids = []
            if hours:
                ids = ids[:33] if hours[0] == "00:00:00" else ids[33:]
            if order == "desc":
                ids.reverse()
            return {"totalAnnouncement": len(ids), "announcements": [announcement(i) for i in ids[:30]]}

        with patch("backend.catalog.ingest.MAX_PAGES", 1), patch.object(self.source, "fetch", side_effect=fetch):
            self.ingest()
        self.assertEqual(set(self.store.rows), {str(i) for i in range(125)})
        self.assertEqual(self.store.audits[DAY]["sz"], 0)
        self.assertFalse(any(p == "sz" and order == "desc" for p, _, _, order, _ in calls))
        self.assertIn(("szmb", "", ("12:00:00", "23:59:59"), "desc", 1), calls)
        self.assertTrue(all(row["catalog_plate"] == "sz" for row in self.store.rows.values()))

    def test_subplate_may_return_sibling_column_but_not_other_exchange(self):
        def fetch_with(stray):
            def fetch(day, page, *, plate, order="asc", **options):
                ids = list({"sz": range(65), "szmb": range(35), "szcy": range(35, 65)}.get(plate, []))
                if order == "desc":
                    ids.reverse()
                items = [announcement(i) for i in ids[:30]]
                for item in items:
                    item["pageColumn"] = "SZZB" if plate == "szmb" else "SZCY"
                if plate == "szmb" and items:
                    items[0]["pageColumn"] = stray
                return {"totalAnnouncement": len(ids), "announcements": items}
            return fetch

        with patch("backend.catalog.ingest.MAX_PAGES", 1), \
                patch.object(self.source, "fetch", side_effect=fetch_with("SZCY")):
            self.ingest()
        self.assertEqual(len(self.store.rows), 65)

        self.store = FakeStore()
        self.progress.path.unlink(missing_ok=True)
        with patch("backend.catalog.ingest.MAX_PAGES", 1), \
                patch.object(self.source, "fetch", side_effect=fetch_with("SHZB")), \
                self.assertRaisesRegex(ValueError, "返回其他板块 SHZB"):
            self.ingest()

    def test_equal_child_totals_with_overlapping_ids_trigger_parent_recovery(self):
        called = []

        def fetch(day, page, *, plate, order="asc", sort_name="code", **options):
            called.append((plate, sort_name, order))
            # 分项合计65，但两组都含34；只有父查询的倒序首页能补回64。
            ids = list({"sz": range(65), "szmb": range(35), "szcy": range(34, 64)}.get(plate, []))
            if order == "desc":
                ids.reverse()
            return {"totalAnnouncement": len(ids), "announcements": [announcement(i) for i in ids[:30]]}

        with patch("backend.catalog.ingest.MAX_PAGES", 1), patch.object(self.source, "fetch", side_effect=fetch):
            self.ingest()
        self.assertIn(("sz", "time", "desc"), called)
        self.assertEqual(set(self.store.rows), {str(i) for i in range(65)})
        self.assertEqual(self.store.audits[DAY]["sz"], 0)

    def test_code_ties_at_window_boundary_are_filled_by_stock(self):
        calls = []

        def fetch(day, page, *, plate, order="asc", stock="", **options):
            calls.append((plate, order, page, stock))
            ids = list(range(96)) if plate == "sz" else []
            if stock:
                ids = [i for i in ids if (i < 70) == (stock == "000000,group1")]
            if order == "desc":
                if stock:
                    ids.reverse()
                else:
                    # 代码降序时，同一代码内部仍按来源原有顺序排列。
                    ids = ids[70:] + ids[:70]
            offset = (page - 1) * 30
            rows = [dict(announcement(i), secCode="000000" if i < 70 else "000001",
                         orgId="group1" if i < 70 else "group2") for i in ids[offset:offset + 30]]
            return {"totalAnnouncement": len(ids), "announcements": rows}

        with patch("backend.catalog.ingest.MAX_PAGES", 2), patch.object(self.source, "fetch", side_effect=fetch):
            self.ingest()
        self.assertEqual(len(self.store.rows), 96)
        self.assertEqual(self.store.audits[DAY]["sz"], 0)
        self.assertIn(("sz", "asc", 1, "000000,group1"), calls)
        self.assertLessEqual(max(page for _, _, page, _ in calls), 2)

    def test_interrupted_fetch_reuses_already_fetched_pages(self):
        self.source.ids = list(range(90))
        fetch = self.source.fetch

        def interrupt(day, page, **filters):
            if filters["plate"] == "sz" and page == 3:
                raise OSError("模拟采集时连接中断")
            return fetch(day, page, **filters)

        with patch.object(self.source, "fetch", side_effect=interrupt), self.assertRaises(OSError):
            self.ingest()
        self.assertFalse(self.store.rows)
        self.source.calls.clear()
        self.ingest()
        self.assertNotIn((DAY, "sz", "asc", 2), self.source.calls)
        self.assertIn((DAY, "sz", "asc", 3), self.source.calls)
        self.assertEqual(len(self.store.rows), 90)

    def test_resumed_date_range_keeps_completed_day_in_gap_summary(self):
        last = date(2025, 3, 5)
        self.source.ids = [1, 1]
        fetch = self.source.fetch

        def two_days(day, page, **filters):
            if day == last:
                return {"totalAnnouncement": 0, "announcements": None}
            return fetch(day, page, **filters)

        def stop_on_last(day, page, **filters):
            if day == last:
                raise OSError("模拟第二天开始时断线")
            return two_days(day, page, **filters)

        with patch.object(self.source, "fetch", side_effect=stop_on_last), self.assertRaises(OSError):
            run(DAY, last, "none", self.folder, self.calendar, self.source, self.store, self.progress)
        with patch.object(self.source, "fetch", side_effect=two_days) as resumed, patch("builtins.print") as output:
            run(DAY, last, "none", self.folder, self.calendar, self.source, self.store, self.progress)
        self.assertTrue(all(call.args[0] == last for call in resumed.call_args_list))
        output.assert_any_call("本段有差额 1 天，各板块绝对差额合计 1 条", flush=True)

    def test_cross_plate_duplicate_is_counted_once_and_audited(self):
        def fetch(day, page, *, plate, **options):
            ids = [1] if plate == "sh" else [1, 2] if plate == "sz" else []
            return {"totalAnnouncement": len(ids), "announcements": [announcement(i) for i in ids]}

        with patch.object(self.source, "fetch", side_effect=fetch):
            self.ingest()
        self.assertEqual(self.store.rows["1"]["catalog_plate"], "sh")
        self.assertEqual(self.store.audits[DAY], {"sh": 0, "sz": 1, "bj": 0})

    def test_final_first_page_can_rotate_among_complete_plate_ids(self):
        fetch = self.source.fetch
        first_calls = 0

        def rotate(day, page, **filters):
            nonlocal first_calls
            result = fetch(day, page, **filters)
            if filters["plate"] == "sz" and page == 1:
                first_calls += 1
                if first_calls == 2:
                    result["announcements"][0] = announcement(30)
            return result

        with patch.object(self.source, "fetch", side_effect=rotate):
            self.ingest()
        self.assertEqual(first_calls, 2)
        self.assertEqual(len(self.store.rows), 31)
        self.assertFalse(self.progress.path.exists())

    def test_final_changed_total_uses_latest_count_and_commits_valid_rows(self):
        fetch = self.source.fetch
        first_calls = 0

        def drift(day, page, **filters):
            nonlocal first_calls
            result = fetch(day, page, **filters)
            if filters["plate"] == "sz" and page == 1:
                first_calls += 1
                if first_calls == 2:
                    result["totalAnnouncement"] += 2
                    result["announcements"][0] = announcement(32)
            return result

        with patch.object(self.source, "fetch", side_effect=drift):
            self.ingest()
        self.assertIn("32", self.store.rows)
        self.assertEqual(len(self.store.rows), 32)
        self.assertEqual(self.store.audits[DAY]["sz"], 1)
        self.assertFalse(self.progress.path.exists())

    def test_short_page_is_not_a_successful_scan(self):
        with (
            patch.object(self.source, "fetch", return_value={"totalAnnouncement": 1, "announcements": []}),
            self.assertRaisesRegex(ValueError, "条数不符"),
        ):
            self.ingest()
        self.assertFalse(self.store.rows)

    def test_empty_day(self):
        self.source = FakeSource([])
        self.assertEqual(self.ingest(), 0)
        self.assertFalse(self.store.rows)

    def simulate_pdf_volume(self):
        root = self.folder / "external" / "pdfs"
        root.mkdir(parents=True)
        (root / MARKER).write_bytes(SIGNATURE)
        for mocked in (patch.dict(os.environ, PDF_ARCHIVE_DIR=str(root)),
                       patch("backend.catalog.pdf_volume.mounted", return_value=True)):
            mocked.start()
            self.addCleanup(mocked.stop)
        return root

    def test_network_contract_and_archive_without_network(self):
        source = CatalogSource()
        payload = b"%PDF-1.7\nfake\n%%EOF\n"
        response = io.BytesIO(payload)
        response.headers = {"Content-Length": str(len(payload))}
        root = self.simulate_pdf_volume()
        with patch.object(source, "open", return_value=response), open_pdf_root() as fd:
            archive = source.archive(official_url("archive/1.pdf"), fd, DAY.year)
            self.assertEqual(archive.sha256, hashlib.sha256(payload).hexdigest())
            self.assertEqual(archive.local_path, f"2025/{archive.sha256}.pdf")
            self.assertTrue(valid_archive(fd, archive, DAY.year))
            legacy = Archive(f"pdfs/{archive.sha256}.pdf", archive.sha256)
            self.assertTrue(valid_archive(fd, legacy, DAY.year))
            (root / archive.local_path).write_bytes(b"changed")
            self.assertFalse(valid_archive(fd, archive, DAY.year))
        with patch.object(source, "open", return_value=io.BytesIO(b"{}")) as mock_open:
            self.assertEqual(source.fetch(DAY, 2, plate="sz", order="desc"), {})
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
        self.assertEqual(fields["plate"], ["sz"])
        self.assertEqual(fields["sortName"], ["time"])
        self.assertEqual(fields["sortType"], ["desc"])
        with patch.object(source, "open") as transport, self.assertRaises(ValueError):
            source.fetch(DAY, 101, plate="sz")
        transport.assert_not_called()
        with self.assertRaises(ValueError):
            official_url("//other.invalid/x")

    def test_stock_and_time_window_are_preserved_in_request(self):
        source = CatalogSource()
        with patch.object(source, "open", return_value=io.BytesIO(b"{}")) as transport:
            source.fetch(DAY, 1, plate="szcy", trade="制造业", hours=("12:00:00", "23:59:59"),
                         stock="000000,group1", sort_name="code")
        fields = parse_qs(transport.call_args.args[0].data.decode())
        self.assertEqual(fields["stock"], ["000000,group1"])
        self.assertEqual(fields["trade"], ["制造业"])
        self.assertEqual(fields["plate"], ["szcy"])
        self.assertEqual(fields["seDate"], [f"{DAY} 12:00:00~{DAY} 23:59:59"])

    def test_delay_before_each_request(self):
        source = CatalogSource()
        # 首次等 1 秒；第二次已花 0.75 秒处理响应；第三次已超过所需间隔。
        with (
            patch.object(source.opener, "open") as transport,
            patch("backend.catalog.source.random.uniform", return_value=1.0),
            patch("backend.catalog.source.time.monotonic", side_effect=[1.0, 1.75, 2.0, 3.5, 3.5]),
            patch("backend.catalog.source.time.sleep") as wait,
        ):
            for _ in range(3):
                source.open(Request(official_url("archive/1.pdf")))
        self.assertEqual(transport.call_count, 3)
        self.assertEqual([call.args[0] for call in wait.call_args_list], [1.0, 0.25])
        self.assertEqual(source.request_count, 3)

    def test_truncated_archive_leaves_no_file(self):
        source = CatalogSource()
        response = io.BytesIO(b"%PDF-1.7")
        response.headers = {"Content-Length": "100"}
        root = self.simulate_pdf_volume()
        with (
            open_pdf_root() as fd,
            patch.object(source, "open", return_value=response),
            self.assertRaisesRegex(ValueError, "长度"),
        ):
            source.archive(official_url("archive/1.pdf"), fd, DAY.year)
        self.assertEqual(list((root / str(DAY.year)).iterdir()), [])

    def test_buyback_archive_backfill_and_rerun(self):
        self.simulate_pdf_volume()
        self.source = FakeSource([0, 1])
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
