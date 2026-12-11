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


class DictionaryIntegrationTests(GatewayExtractIntegrationTests):
    """字典的保存、搭配和事件读取，在真库上走一遍。"""

    def spec(self):
        import json

        from backend.extraction import dictionary as dictionaries

        return json.loads(json.dumps(dictionaries.BUILTIN[dictionaries.SUGGESTED].spec))

    def test_saved_versions_are_numbered_and_come_back_in_field_order(self):
        from backend.buyback import FIELDS
        from backend.extraction import dictionary as dictionaries

        taken = [row["version"] for row in self.conn.execute("SELECT version FROM buyback_dictionaries")]
        expected = max([int(v[1:]) for v in taken if v[1:].isdigit()], default=0) + 1
        first = dictionaries.save(self.spec(), note="测试", conn=self.conn)
        second = dictionaries.save(self.spec(), conn=self.conn)
        self.assertEqual((first.version, second.version), (f"v{expected}", f"v{expected + 1}"))
        loaded = dictionaries.get(first.version, conn=self.conn)
        self.assertEqual(list(loaded.spec["fields"]), list(FIELDS))
        self.assertEqual(loaded.choices()["stage"]["options"][0], "提议")
        self.assertEqual(dictionaries.versions(conn=self.conn)[0].version, second.version)

    def test_prompt_follows_its_latest_binding(self):
        from backend.extraction import dictionary as dictionaries

        prompt = f"t{uuid4().hex[:8]}"
        self.assertEqual(dictionaries.for_prompt(prompt, conn=self.conn).version, "v0")
        saved = dictionaries.save(self.spec(), conn=self.conn)
        dictionaries.bind(prompt, saved.version, conn=self.conn)
        self.assertEqual(dictionaries.for_prompt(prompt, conn=self.conn).version, saved.version)
        dictionaries.bind(prompt, "v0", conn=self.conn)
        self.assertEqual(dictionaries.for_prompt(prompt, conn=self.conn).version, "v0")
        self.assertEqual(dictionaries.bindings(conn=self.conn)[prompt], "v0")
        self.assertEqual(dictionaries.for_prompt("ref-options", conn=self.conn).version, "ref-options")
        with self.assertRaises(dictionaries.DictionaryUnavailable):
            dictionaries.bind(prompt, "v999", conn=self.conn)

    def test_every_revision_of_a_round_is_readable_through_the_function(self):
        code, day = "000000.SZ", "2025-03-03"
        self.conn.execute("RESET ROLE")
        for number, hour in ((1, 10), (2, 11)):
            self.conn.execute("""
                INSERT INTO raw_announcements (announcement_id, security_code, security_name, exchange, title,
                    topic, official_url, announcement_time_ms, announced_at, available_at)
                VALUES (%s, %s, '示例公司', 'SZ', '示例回购公告', 'share_buyback', 'https://example.invalid/a',
                        0, %s, %s)
            """, (f"{self.batch}-{number}", code, f"{day} {hour}:00+08", f"{day} {hour}:00+08"))
        self.conn.execute("SET LOCAL ROLE fw_app")
        ids = []
        for number, stage in ((1, "预案"), (2, "进展")):
            ids.append(self.conn.execute("""
                INSERT INTO pit_buyback_events (announcement_id, security_code, first_plan_date, stage,
                    prompt_version, model, evidence)
                VALUES (%s, %s, '2025-03-01', %s, 'test', 'test-model', '{}') RETURNING id
            """, (f"{self.batch}-{number}", code, stage)).fetchone()["id"])
        self.conn.execute("INSERT INTO buyback_event_dictionary (event_id, dictionary_version) VALUES (%s, 'ref-options')",
                          (ids[1],))
        rows = self.conn.execute("""
            SELECT e.stage, e.revision, coalesce(d.dictionary_version, 'v0') AS dictionary_version
            FROM fn_buyback_events_as_of(%s) e LEFT JOIN buyback_event_dictionary d ON d.event_id = e.id
            WHERE e.security_code = %s AND e.first_plan_date = '2025-03-01' AND e.announcement_id LIKE %s
            ORDER BY e.revision
        """, (f"{day} 12:00+08", code, self.batch + "%")).fetchall()
        self.assertEqual([(r["stage"], r["dictionary_version"]) for r in rows], [("预案", "v0"), ("进展", "ref-options")])
        earlier = self.conn.execute(
            "SELECT count(*) AS n FROM fn_buyback_events_as_of(%s) WHERE announcement_id LIKE %s",
            (f"{day} 10:30+08", self.batch + "%")).fetchone()["n"]
        self.assertEqual(earlier, 1)
