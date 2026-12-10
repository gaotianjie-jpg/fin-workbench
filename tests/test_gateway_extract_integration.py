"""在已迁移的专用测试库上验证工作流 01 的表：授权、只增、实验留档的读写。写入全部回滚。"""

import os
from unittest import SkipTest, TestCase
from uuid import uuid4

from psycopg.types.json import Json, Jsonb

TABLES = ("lab_batches", "lab_runs", "gateway_limit_changes", "cost_settings",
          "buyback_dictionaries", "buyback_prompt_dictionary", "buyback_event_dictionary")


class GatewayExtractIntegrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = os.getenv("WORKBENCH_TEST_DATABASE_URL")
        if not cls.url:
            raise SkipTest("未提供专用测试库连接串 WORKBENCH_TEST_DATABASE_URL")
        import psycopg
        from psycopg.rows import dict_row

        cls.psycopg = psycopg
        cls.conn = psycopg.connect(cls.url, row_factory=dict_row)
        cls.addClassCleanup(cls.conn.close)

    def setUp(self):
        self.addCleanup(self.conn.rollback)
        self.batch = uuid4().hex
        self.conn.execute("SET LOCAL ROLE fw_app")

    def as_role(self, role):
        self.conn.execute("RESET ROLE")
        self.conn.execute(self.psycopg.sql.SQL("SET LOCAL ROLE {}").format(self.psycopg.sql.Identifier(role)))

    def denied(self, statement, error=None):
        self.conn.execute("SAVEPOINT before_denied")
        with self.assertRaises(error or self.psycopg.errors.InsufficientPrivilege):
            self.conn.execute(statement)
        self.conn.execute("ROLLBACK TO SAVEPOINT before_denied")

    def add_run(self):
        self.conn.execute("INSERT INTO lab_batches (id, kind, params, role_code) VALUES (%s, 'repeat', %s, 'research')",
                          (self.batch, Jsonb({"n": 3})))
        request = {"model": "buyback", "messages": [], "enable_thinking": False, "a": 1}
        return self.conn.execute("""
            INSERT INTO lab_runs (batch_id, seq, route, status, http_status, request_json, response_json)
            VALUES (%s, 1, 'buyback', 'ok', 200, %s, %s) RETURNING id
        """, (self.batch, Json(request), Json({"status": 200}))).fetchone()["id"]

    def test_app_account_can_only_append(self):
        self.add_run()
        for table in TABLES:
            with self.subTest(table=table):
                self.conn.execute(f"SELECT count(*) FROM {table}")
                self.denied(f"UPDATE {table} SET created_at = now()")
                self.denied(f"DELETE FROM {table}")

    def test_request_json_keeps_key_order(self):
        run_id = self.add_run()
        row = self.conn.execute("SELECT request_json::text AS raw FROM lab_runs WHERE id = %s", (run_id,)).fetchone()
        self.assertLess(row["raw"].index('"model"'), row["raw"].index('"a"'))

    def test_same_seq_is_not_stored_twice(self):
        self.add_run()
        again = self.conn.execute("""
            INSERT INTO lab_runs (batch_id, seq, route, status) VALUES (%s, 1, 'buyback', 'ok')
            ON CONFLICT (batch_id, seq) DO NOTHING RETURNING id
        """, (self.batch,)).fetchone()
        self.assertIsNone(again)

    def test_analyst_cannot_read_announcement_text_kept_in_runs(self):
        self.add_run()
        self.as_role("ro_analyst")
        self.conn.execute("SELECT id, status, cost_usd, cached_tokens FROM lab_runs")
        self.denied("SELECT request_json FROM lab_runs")
        self.denied("SELECT answer FROM lab_runs")
        self.denied("INSERT INTO cost_settings (settings, role_code) VALUES ('{}', 'research')")

    def test_all_revisions_reader_is_callable_and_respects_the_cutoff(self):
        for role in ("fw_app", "ro_analyst"):
            with self.subTest(role=role):
                self.as_role(role)
                rows = self.conn.execute(
                    "SELECT * FROM fn_buyback_events_as_of('1990-01-01'::timestamptz)").fetchall()
                self.assertEqual(rows, [])
                self.denied("SELECT stage FROM pit_buyback_events")
