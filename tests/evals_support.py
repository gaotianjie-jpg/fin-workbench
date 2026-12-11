"""评测测试共用的小件：借用测试连接、造虚构公告、造抽取结果。样例全是虚构公司。"""

import os
from decimal import Decimal
from unittest import SkipTest, TestCase
from unittest.mock import patch
from uuid import uuid4

from backend.buyback import FIELDS
from backend.common import db
from backend.extraction import ExtractionResult


class Borrowed:
    """让被测代码里的 with db.connect() 用上测试连接，退出时不提交也不关闭。"""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *exc):
        return False


def cell(value, quote=None, page=1):
    return {"value": value, "quote": quote or f"原文写着{value}。", "page": page, "verified": True}


def cells(**values):
    """八个字段的证据，没给的留空。"""
    return {name: (cell(values[name]) if values.get(name) else None) for name in FIELDS}


def result(announcement_id, evidence, *, verified=True, cost="0.001", total_ms=1000, ttft_ms=200,
           model="示例模型"):
    return ExtractionResult(
        announcement_id=announcement_id, prompt_version="ref", route="buyback", model=model,
        verified=verified, raw_verified=verified, values=dict.fromkeys(FIELDS), evidence=evidence,
        input_tokens=100, output_tokens=20, reasoning_tokens=0,
        cost_usd=None if cost is None else Decimal(cost), ttft_ms=ttft_ms, total_ms=total_ms,
        trace_id=uuid4().hex,
    )


class DatabaseCase(TestCase):
    """要数据库的评测测试：全部写入在事务里，结束回滚。"""

    @classmethod
    def setUpClass(cls):
        url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
        if not url:
            raise SkipTest("未提供专用测试库连接串 WORKBENCH_TEST_DATABASE_URL")
        import psycopg
        from psycopg.rows import dict_row

        cls.psycopg = psycopg
        cls.conn = psycopg.connect(url, row_factory=dict_row)
        cls.addClassCleanup(cls.conn.close)

    def setUp(self):
        self.addCleanup(self.conn.rollback)
        self.tag = uuid4().hex[:10]
        borrowed = patch.object(db, "connect", side_effect=lambda *a, **k: Borrowed(self.conn))
        borrowed.start()
        self.addCleanup(borrowed.stop)

    def as_app(self):
        self.conn.execute("SET LOCAL ROLE fw_app")

    def clean_evals(self):
        """把库里已有的评测数据挪开（开发库里常有真跑出来的），事务回滚后原样回来。"""
        self.conn.execute("RESET ROLE")
        tables = [row["tablename"] for row in self.conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename LIKE 'eval\\_%'")]
        for table in tables:
            self.conn.execute(f"ALTER TABLE public.{table} DISABLE TRIGGER USER")
        self.conn.execute("TRUNCATE " + ", ".join(f"public.{table}" for table in tables) + " CASCADE")
        for table in tables:
            self.conn.execute(f"ALTER TABLE public.{table} ENABLE TRIGGER USER")

    def announcements(self, count, title="关于回购公司股份的进展公告", day="2001-06-04"):
        """造几份虚构公司的回购公告，返回编号列表。日期放在 2001 年，和库里的真公告隔开。"""
        ids = []
        self.conn.execute("RESET ROLE")
        self.serial = getattr(self, "serial", 0)
        for _ in range(count):
            self.serial += 1
            announcement_id = f"t{self.tag}{self.serial:03d}"
            self.conn.execute("""
                INSERT INTO raw_announcements (announcement_id, security_code, security_name, exchange,
                    title, topic, official_url, local_path, sha256, announcement_time_ms, announced_at,
                    available_at)
                VALUES (%s, '000000.SZ', '虚构公司', 'SZ', %s, 'share_buyback', 'https://example.invalid/x',
                    'x.pdf', %s, 991640000000, %s::date + time '16:00' AT TIME ZONE 'Asia/Shanghai',
                    %s::date + interval '1 day 9 hours')
            """, (announcement_id, title, uuid4().hex * 2, day, day))
            ids.append(announcement_id)
        return ids
