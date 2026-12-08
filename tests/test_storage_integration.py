"""在已迁移的专用测试库上验证角色授权，所有测试写入均在结束时回滚。"""

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import SkipTest, TestCase
from uuid import uuid4

from backend.catalog.recompute import recompute
from backend.catalog.rules import TradingCalendar
from backend.ledger import LedgerEntry, compute_hash


class StorageIntegrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
        if not url:
            raise SkipTest("未提供专用测试库连接串 WORKBENCH_TEST_DATABASE_URL")
        import psycopg

        cls.psycopg = psycopg
        cls.conn = psycopg.connect(url)
        cls.addClassCleanup(cls.conn.close)

    def setUp(self):
        self.addCleanup(self.conn.rollback)
        self.conn.execute("SET LOCAL ROLE fw_app")
        self.start = datetime(2025, 1, 7, 15, tzinfo=timezone(timedelta(hours=8)))
        self.prefix = uuid4().hex

    def insert_event(self, sequence, first_plan_date=None, announced=None):
        announcement_id = f"{self.prefix}-{sequence}"
        available = self.start + timedelta(days=sequence)
        announced = announced or available
        self.conn.execute("""
            INSERT INTO raw_announcements (
                announcement_id, security_code, security_name, exchange, title, topic,
                official_url, announced_at, announcement_time_ms, available_at
            ) VALUES (%s, '000000.SZ', '示例科技', 'SZ', '股份回购', 'share_buyback',
                      'https://example.invalid/test', %s, %s, %s)
        """, (announcement_id, announced, int(announced.timestamp()) * 1000, available))
        return self.conn.execute("""
            INSERT INTO pit_buyback_events (
                announcement_id, security_code, first_plan_date, prompt_version,
                model, available_at, evidence
            ) VALUES (%s, '000000.SZ', %s, 'v1', '示例', %s, '{}')
            ON CONFLICT DO NOTHING RETURNING id
        """, (announcement_id, first_plan_date, available)).fetchone()[0]

    def test_as_of_and_unknown_rounds(self):
        first_id = self.insert_event(0, self.start.date())
        self.insert_event(1, self.start.date())
        # 公告只有上一日的日期；用例先写入一个保守但可继续校正的时间。
        self.insert_event(2, announced=(self.start + timedelta(days=1)).replace(hour=0))
        self.insert_event(3)
        self.conn.execute("RESET ROLE")
        self.conn.execute("SET LOCAL ROLE ro_analyst")
        for days, expected in ((-1, []), (0, [(0, 1)]), (1, [(1, 2)]),
                               (3, [(1, 2), (2, 1), (3, 1)])):
            with self.subTest(days=days):
                rows = self.conn.execute("""
                    SELECT announcement_id, revision FROM fn_get_buyback_as_of(%s)
                    WHERE announcement_id LIKE %s ORDER BY announcement_id
                """, (self.start + timedelta(days=days), self.prefix + "%")).fetchall()
                self.assertEqual(rows, [(f"{self.prefix}-{n}", revision) for n, revision in expected])
        known = self.conn.execute("""
            SELECT announcement_time_known FROM raw_announcements
            WHERE announcement_id LIKE %s ORDER BY announcement_id
        """, (self.prefix + "%",)).fetchall()
        self.assertEqual(known, [(True,), (True,), (False,), (True,)])
        self.conn.execute("SET LOCAL ROLE fw_app")
        corrected = self.start + timedelta(hours=18, minutes=15)
        self.conn.execute(
            "UPDATE raw_announcements SET available_at = %s WHERE announcement_id = %s",
            (corrected, self.prefix + "-0"),
        )
        self.assertIsNone(self.conn.execute(
            "SELECT id FROM fn_get_buyback_as_of(%s) WHERE id = %s", (self.start, first_id),
        ).fetchone())
        self.assertEqual(self.conn.execute(
            "SELECT available_at FROM fn_get_buyback_as_of(%s) WHERE id = %s", (corrected, first_id),
        ).fetchone(), (corrected,))
        self.conn.execute("RESET ROLE")
        self.assertEqual(self.conn.execute(
            "SELECT available_at FROM pit_buyback_events WHERE id = %s", (first_id,),
        ).fetchone(), (self.start,))

        # 用本会话的临时目录运行整表重算，生产目录不会参与测试扫描。
        self.conn.execute("""
            CREATE TEMP TABLE raw_announcements
            (announcement_id text PRIMARY KEY, announcement_time_ms bigint, available_at timestamptz)
            ON COMMIT DROP
        """)
        midnight = self.start.replace(hour=0)
        self.conn.execute("INSERT INTO pg_temp.raw_announcements VALUES ('示例', %s, %s)",
                          (int(midnight.timestamp()) * 1000, self.start))
        calendar = TradingCalendar.load()
        self.assertEqual(recompute(self.conn, calendar), (1, 1))
        self.assertEqual(recompute(self.conn, calendar), (1, 0))
        self.assertEqual(self.conn.execute(
            "SELECT available_at FROM pg_temp.raw_announcements",
        ).fetchone(), (corrected,))
        self.conn.execute("SET LOCAL ROLE ro_analyst")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            self.conn.execute("SELECT amount_upper FROM pit_buyback_events")

    def test_sql_digest_and_read_only_history(self):
        event_id = self.insert_event(0)
        args = (event_id, self.start + timedelta(microseconds=1), "跑赢:行业", 20,
                Decimal("0.5500"), "示例模型")
        insert = """
            INSERT INTO prediction_signal_ledger
                (event_id, registered_at, target, horizon_days, probability, model_version)
            VALUES (%s, %s, %s, %s, %s, %s)
        """
        self.conn.execute("SAVEPOINT before_invalid_time")
        with self.assertRaises(self.psycopg.errors.RaiseException):
            self.conn.execute(insert, (event_id, self.start, *args[2:]))
        self.conn.execute("ROLLBACK TO SAVEPOINT before_invalid_time")
        self.conn.execute(insert, args)
        self.conn.execute("RESET ROLE")
        self.conn.execute("SET LOCAL ROLE ro_analyst")
        values = self.conn.execute("""
            SELECT id, event_id, registered_at, target, horizon_days, probability,
                   model_version, previous_hash, row_hash
            FROM prediction_signal_ledger WHERE event_id = %s
        """, (event_id,)).fetchone()
        entry = LedgerEntry(*values)
        self.assertEqual(compute_hash(entry), entry.row_hash)
        self.conn.execute("RESET ROLE")
        self.conn.execute("SET LOCAL ROLE fw_app")
        self.conn.execute(
            "UPDATE raw_announcements SET available_at = %s WHERE announcement_id = %s",
            (self.start + timedelta(days=1), self.prefix + "-0"),
        )
        self.conn.execute("SAVEPOINT before_stale_time")
        with self.assertRaises(self.psycopg.errors.RaiseException):
            self.conn.execute(insert, args)
        self.conn.execute("ROLLBACK TO SAVEPOINT before_stale_time")
        self.conn.execute("SET LOCAL ROLE ro_analyst")
        self.assertEqual(self.conn.execute(
            "SELECT row_hash FROM prediction_signal_ledger WHERE id = %s", (entry.id,),
        ).fetchone(), (entry.row_hash,))
        self.conn.execute("SET LOCAL ROLE fw_app")
        for sql in ("UPDATE prediction_signal_ledger SET probability = 1 WHERE false",
                    "DELETE FROM prediction_settlements WHERE false"):
            with self.subTest(sql=sql):
                self.conn.execute("SAVEPOINT before_denied_write")
                with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
                    self.conn.execute(sql)
                self.conn.execute("ROLLBACK TO SAVEPOINT before_denied_write")
