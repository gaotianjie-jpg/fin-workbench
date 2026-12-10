"""在已迁移的专用测试库上验证公共层：会话变量、只增表的授权、各模块的读写。写入全部回滚。"""

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import SkipTest, TestCase
from unittest.mock import patch
from uuid import uuid4

from backend.common import alerts, db, effects, feedback, llm, prompts

SHANGHAI = timezone(timedelta(hours=8))
NEW_TABLES = ("llm_calls", "effect_metrics", "feedback", "prompt_versions", "alerts", "alert_acks")


class IntegrationBase(TestCase):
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
        self.tag = uuid4().hex[:12]
        self.conn.execute("SET LOCAL ROLE fw_app")

    def as_role(self, role):
        self.conn.execute("RESET ROLE")
        self.conn.execute(self.psycopg.sql.SQL("SET LOCAL ROLE {}").format(self.psycopg.sql.Identifier(role)))

    def denied(self, statement, error=None):
        self.conn.execute("SAVEPOINT before_denied")
        with self.assertRaises(error or self.psycopg.errors.InsufficientPrivilege):
            self.conn.execute(statement)
        self.conn.execute("ROLLBACK TO SAVEPOINT before_denied")

    def one(self, statement, values=None):
        return self.conn.execute(statement, values).fetchone()


class CommonIntegrationTests(IntegrationBase):
    def test_session_variables_reach_sql_and_end_with_the_transaction(self):
        state = "SELECT app_role() AS role, app_as_of() AS as_of, app_is_replay() AS replay, now() AS now"
        row = self.one(state)
        self.assertEqual((row["role"], row["replay"], row["as_of"]), (None, False, row["now"]))
        moment = datetime(2025, 3, 4, 15, tzinfo=SHANGHAI)
        db.apply_context(self.conn, role="compliance", as_of=moment, trace_id="t-1")
        row = self.one(state)
        self.assertEqual((row["role"], row["replay"], row["as_of"]), ("compliance", True, moment))
        self.assertEqual(self.one("SELECT current_setting('app.trace_id') AS t")["t"], "t-1")
        db.apply_context(self.conn, role="research")
        row = self.one(state)
        self.assertEqual((row["role"], row["replay"], row["as_of"]), ("research", False, row["now"]))
        self.conn.rollback()
        self.assertIsNone(self.one("SELECT app_role() AS role")["role"])

    def test_analyst_gets_context_from_backend_but_cannot_change_it_in_a_query(self):
        self.as_role("ro_analyst")
        moment = datetime(2025, 3, 4, 15, tzinfo=SHANGHAI)
        db.apply_context(self.conn, role="research", as_of=moment, identity="analyst")
        row = self.one("SELECT app_role() AS role, app_as_of() AS as_of")
        self.assertEqual((row["role"], row["as_of"]), ("research", moment))
        # 模型被诱导后写出的单条查询：想在查询里把自己改成合规岗。
        self.denied("SELECT set_config('app.role', 'compliance', true)")
        self.denied("WITH x AS MATERIALIZED (SELECT set_config('app.role', 'compliance', true)) "
                    "SELECT * FROM x, staff_roles")
        self.assertEqual(self.one("SELECT app_role() AS role")["role"], "research")
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege), self.conn.transaction():
            db.apply_context(self.conn, role="research", identity="app")

    def test_real_logins_work_through_the_common_entry(self):
        base = self.url.rsplit("@", 1)[1]
        env = {"DATABASE_URL": f"postgresql://fw_app@{base}",
               "ANALYST_DATABASE_URL": f"postgresql://ro_analyst@{base}"}
        moment = datetime(2024, 6, 3, 15, tzinfo=SHANGHAI)
        with patch.dict(os.environ, env):
            try:
                db.connect().close()
            except self.psycopg.OperationalError:
                self.skipTest("测试库不允许免密登录应用账号")
            for identity, user in (("app", "fw_app"), ("analyst", "ro_analyst")):
                with self.subTest(identity=identity), \
                        db.session(role="product", as_of=moment, identity=identity) as conn:
                    row = conn.execute(
                        "SELECT current_user AS u, app_role() AS role, app_as_of() AS as_of").fetchone()
                    self.assertEqual((row["u"], row["role"], row["as_of"]), (user, "product", moment))
            with db.connect("analyst") as conn:
                self.assertIsNone(conn.execute("SELECT app_role() AS role").fetchone()["role"])

    def test_new_tables_are_append_only_for_app_and_read_only_for_analyst(self):
        effects.record("extract", f"通过率-{self.tag}", 92.5, unit="%", conn=self.conn)
        columns = dict(zip(NEW_TABLES, ("purpose", "value", "verdict", "body", "title", "note"), strict=True))
        for table in NEW_TABLES:
            with self.subTest(table=table, role="fw_app"):
                self.denied(f"UPDATE {table} SET {columns[table]} = {columns[table]} WHERE false")
                self.denied(f"DELETE FROM {table} WHERE false")
                self.denied(f"TRUNCATE {table} CASCADE")
        self.denied("INSERT INTO effect_metrics (stage, metric, value, recorded_at) "
                    "VALUES ('extract', '改时间', 1, now())")
        self.as_role("ro_analyst")
        for table in NEW_TABLES:
            with self.subTest(table=table, role="ro_analyst"):
                self.conn.execute(f"SELECT count(*) FROM {table}")
                self.denied(f"DELETE FROM {table} WHERE false")
        self.denied("INSERT INTO effect_metrics (stage, metric, value) VALUES ('extract', '越权', 1)")
        self.denied("INSERT INTO alerts (level, source, title) VALUES ('info', 'x', 'y')")
        # 表的属主也改不了历史：触发器直接拒绝。
        self.conn.execute("RESET ROLE")
        self.denied("UPDATE effect_metrics SET value = 0", self.psycopg.errors.RaiseException)
        self.denied("DELETE FROM feedback", self.psycopg.errors.RaiseException)

    def test_effects_keep_history_and_report_latest(self):
        metric = f"整份核对通过率-{self.tag}"
        effects.record("extract", metric, 62, unit="%", version="ref/a", lesson=2, sample_size=16,
                       conn=self.conn)
        newest = effects.record("extract", metric, Decimal("91.7"), unit="%", version="ref/b", lesson=2,
                                sample_size=24, note="加了对齐", conn=self.conn)
        effects.record("qa", f"首字延迟-{self.tag}", 850, unit="毫秒", lesson=5, conn=self.conn)
        items = [item for item in effects.read(conn=self.conn) if self.tag in item["metric"]]
        self.assertEqual([item["stage"] for item in items], ["extract", "qa"])
        extract = items[0]
        self.assertEqual((extract["latest"]["id"], extract["latest"]["value"], extract["latest"]["version"]),
                         (newest, Decimal("91.7"), "ref/b"))
        self.assertEqual([point["value"] for point in extract["history"]], [Decimal("91.7"), Decimal(62)])
        only = effects.read(stage="qa", lesson=5, conn=self.conn)
        self.assertTrue(all(item["stage"] == "qa" for item in only))
        self.assertIn(f"首字延迟-{self.tag}", [item["metric"] for item in only])
        self.denied("INSERT INTO effect_metrics (stage, metric, value) VALUES ('Bad Stage', 'x', 1)",
                    self.psycopg.errors.CheckViolation)

    def test_feedback_summary_counts_latest_verdict_per_field(self):
        kind = f"t_{self.tag}"
        feedback.record(kind, "e1", "wrong", field="amount_upper", role="research", conn=self.conn)
        feedback.record(kind, "e1", "right", field="amount_upper", note="复核后改判", conn=self.conn)
        feedback.record(kind, "e1", "right", field="stage", context={"prompt_version": "ref"}, conn=self.conn)
        row = feedback.record(kind, "e2", "wrong", role="compliance", trace_id="t", conn=self.conn)
        self.assertEqual((row["field"], row["role_code"], row["verdict"]), ("", "compliance", "wrong"))
        result = feedback.read(object_type=kind, conn=self.conn)
        self.assertEqual(result["summary"], {"judged": 3, "right": 2, "wrong": 1, "clicks": 4,
                                             "adoption_rate": 0.6667})
        self.assertEqual(len(result["items"]), 4)
        self.assertEqual(result["items"][1]["context"], {"prompt_version": "ref"})
        one = feedback.read(object_type=kind, object_id="e1", field="amount_upper", conn=self.conn)
        self.assertEqual((one["summary"]["judged"], one["summary"]["adoption_rate"]), (1, 1.0))
        self.assertIsNone(feedback.read(object_type=kind + "x", conn=self.conn)["summary"]["adoption_rate"])
        with self.assertRaises(self.psycopg.errors.ForeignKeyViolation), self.conn.transaction():
            feedback.record(kind, "e3", "right", role="boss", conn=self.conn)

    def test_llm_call_rows_and_stats(self):
        purpose = f"t_{self.tag}"
        base = {"trace_id": "t", "purpose": purpose, "route": "demo", "model": "dashscope/demo",
                "input_tokens": 100, "output_tokens": 20, "reasoning_tokens": 0, "error": None,
                "streamed": True, "thinking": False, "gateway_call_id": "c"}
        for cost, ttft, total, status in (("0.001", 300, 1000, "ok"), ("0.003", 500, 3000, "ok"),
                                          (None, None, 120000, "timeout")):
            self.conn.execute(llm.INSERT, {**base, "cost_usd": cost and Decimal(cost), "ttft_ms": ttft,
                                           "total_ms": total, "status": status})
        (row,) = llm.stats(purpose=purpose, conn=self.conn)
        self.assertEqual((row["calls"], row["ok"], row["cost_total"], row["cost_avg"]),
                         (3, 2, Decimal("0.004"), Decimal("0.002")))
        self.assertEqual((row["ttft_ms_p50"], row["total_ms_p50"]), (400, 2000))
        # 审查第 11 条：没有费用数据的成功调用不拉低均值，覆盖面单独给。
        self.conn.execute(llm.INSERT, {**base, "cost_usd": None, "ttft_ms": 400, "total_ms": 2000, "status": "ok"})
        (row,) = llm.stats(purpose=purpose, conn=self.conn)
        self.assertEqual((row["ok"], row["cost_known"], row["cost_avg"]), (3, 2, Decimal("0.002")))
        # 审查第 6 条：流没传完是一种单独的状态。
        self.conn.execute(llm.INSERT, {**base, "cost_usd": Decimal("0.11"), "ttft_ms": 5, "total_ms": 9,
                                       "status": "incomplete"})
        for bad in ("NaN", "Infinity"):
            self.denied(f"INSERT INTO llm_calls (purpose, route, total_ms, status, cost_usd) "
                        f"VALUES ('{purpose}', 'r', 1, 'ok', '{bad}')", self.psycopg.errors.CheckViolation)
        self.denied(f"INSERT INTO llm_calls (purpose, route, total_ms, status) VALUES ('{purpose}', 'r', 1, 'weird')",
                    self.psycopg.errors.CheckViolation)

    def test_prompt_versions_number_themselves_and_never_overwrite(self):
        name = f"t_{self.tag}"
        with patch.dict(os.environ, {"PROMPTS_DIR": "/nonexistent"}):
            first = prompts.save(name, "第一版", note="初稿", role="research", conn=self.conn)
            second = prompts.save(name, "第二版", conn=self.conn)
            named = prompts.save(name, "对照版", version="ab-1", role="product", conn=self.conn)
            self.assertEqual((first.version, second.version, named.version), ("v1", "v2", "ab-1"))
            self.assertEqual(prompts.save(name, "第三版", conn=self.conn).version, "v3")
            with self.assertRaises(prompts.PromptUnavailable) as caught:
                prompts.save(name, "想覆盖", version="v1", conn=self.conn)
            self.assertEqual(caught.exception.status_code, 409)
            got = prompts.get(name, "v1", conn=self.conn)
            self.assertEqual((got.body, got.source, got.note, got.role_code), ("第一版", "db", "初稿", "research"))
            listed = prompts.versions(name, conn=self.conn)
            self.assertEqual([item["version"] for item in listed], ["v3", "ab-1", "v2", "v1"])
            with self.assertRaises(prompts.PromptUnavailable) as caught:
                prompts.get(name, "v9", conn=self.conn)
            self.assertEqual(caught.exception.status_code, 404)

    def test_alerts_dedupe_until_acked_and_ack_once(self):
        key = f"budget-{self.tag}"
        first = alerts.fire("warning", "gateway", "今日花费到 80%", detail="4.8 / 6 美元", dedup_key=key,
                            conn=self.conn)
        again = alerts.fire("warning", "gateway", "今日花费到 80%", dedup_key=key, conn=self.conn)
        other = alerts.fire("critical", "ingest", f"采集失败-{self.tag}", conn=self.conn)
        self.assertEqual((first["created"], again["created"], again["id"]), (True, False, first["id"]))
        active = [a["id"] for a in alerts.read(active=True, after_id=first["id"] - 1, conn=self.conn)]
        self.assertEqual(active, [other["id"], first["id"]])
        self.assertEqual([a["id"] for a in alerts.read(active=True, after_id=first["id"], conn=self.conn)],
                         [other["id"]])
        acked = alerts.ack(first["id"], role="product", note="已处理", conn=self.conn)
        self.assertEqual((acked["acked_by"], acked["ack_note"]), ("product", "已处理"))
        self.assertIsNotNone(acked["acked_at"])
        repeat = alerts.ack(first["id"], role="research", conn=self.conn)
        self.assertEqual((repeat["acked_by"], repeat["acked_at"]), ("product", acked["acked_at"]))
        self.assertIsNone(alerts.ack(10**12, conn=self.conn))
        self.assertNotIn(first["id"], [a["id"] for a in alerts.read(active=True, conn=self.conn)])
        self.assertIn(first["id"], [a["id"] for a in alerts.read(conn=self.conn, limit=500)])
        # 确认之后同一件事再发生，要重新发一条。
        fresh = alerts.fire("warning", "gateway", "今日花费到 80%", dedup_key=key, conn=self.conn)
        self.assertTrue(fresh["created"])
        self.assertEqual(self.one("SELECT title FROM alerts WHERE id = %s", (first["id"],))["title"],
                         "今日花费到 80%")


class ReviewIntegrationTests(IntegrationBase):
    """GPT 审查之后补的数据库层回归（迁移 0007）。"""

    def shared(self):
        """让接口用测试这条连接、这个事务：写入随回滚消失。"""
        conn = self.conn

        class Shared:
            def __enter__(self):
                return conn

            def __exit__(self, *exc):
                return False

        return patch.object(db, "connect", lambda *args, **kwargs: Shared())

    def test_stats_cost_coverage_aggregates_only_finite_successful_calls(self):
        from fastapi.testclient import TestClient

        from backend import main

        # 用同结构临时表重放 0007 以前允许的行，无需修改公共库约束。
        self.conn.execute("RESET ROLE")
        self.conn.execute("CREATE TEMP TABLE llm_calls AS SELECT * FROM public.llm_calls WITH NO DATA")
        self.conn.execute("""
            INSERT INTO llm_calls (purpose, route, model, status, cost_usd) VALUES
                ('qa', 'r', 'm', 'ok', 0.12), ('qa', 'r', 'm', 'ok', 'NaN'),
                ('qa', 'r', 'm', 'ok', 'Infinity'), ('qa', 'r', 'm', 'ok', '-Infinity'),
                ('qa', 'r', 'm', 'ok', NULL), ('qa', 'r', 'm', 'incomplete', 0.05)
        """)
        with self.shared():
            response = TestClient(main.app).get("/llm/stats?purpose=qa")
        self.assertEqual(response.status_code, 200)
        (row,) = response.json()["items"]
        self.assertEqual([row[k] for k in ("calls", "ok", "cost_known", "cost_total", "cost_avg")],
                         [6, 5, 1, 0.12, 0.12])

    def announce(self, available):
        announcement_id = f"{self.tag}-a"
        self.conn.execute("""
            INSERT INTO raw_announcements (
                announcement_id, security_code, security_name, exchange, title, topic,
                official_url, announced_at, announcement_time_ms, available_at
            ) VALUES (%s, '000000.SZ', '示例科技', 'SZ', '关于回购股份方案的公告', 'share_buyback',
                      'https://example.invalid/test', %s, %s, %s)
        """, (announcement_id, available, int(available.timestamp()) * 1000, available))
        return announcement_id

    def test_replay_hides_an_announcement_from_every_endpoint_that_serves_its_content(self):
        import io
        from contextlib import ExitStack, contextmanager

        from fastapi.testclient import TestClient

        from backend import main
        from backend.buyback import FIELDS
        from backend.catalog import api as catalog_api
        from backend.common.prompts import Prompt
        from backend.extraction import service

        available = datetime(2025, 3, 4, 15, tzinfo=SHANGHAI)
        announcement_id = self.announce(available)
        fields = dict.fromkeys(FIELDS)
        fields["amount_upper"] = {"page": 1, "value": "1万元", "quote": "回购不超过1万元"}

        @contextmanager
        def original(item):
            yield io.BytesIO(b"%PDF-1.7 demo")

        answer = lambda messages, **options: llm.LLMResult(
            text="", route=options["route"], purpose=options["purpose"], trace_id=options["trace_id"],
            data=fields, model="示例模型", total_ms=1)
        requests = (("GET", ""), ("GET", "/pdf"), ("GET", "/pages"), ("POST", "/extract"))
        with ExitStack() as stack:
            stack.enter_context(self.shared())
            stack.enter_context(patch.object(catalog_api, "open_original", original))
            stack.enter_context(patch.object(catalog_api, "read_pages", return_value=["回购不超过1万元。"]))
            stack.enter_context(patch.object(service, "read_pages", return_value=["回购不超过1万元。"]))
            stack.enter_context(patch.object(service, "require_pdf_volume"))
            stack.enter_context(patch.object(
                service.prompts, "get", return_value=Prompt("buyback_extract", "t", "提示词", "db")))
            gateway = stack.enter_context(patch.object(service.llm, "chat", side_effect=answer))
            client = TestClient(main.app)
            before = {"X-Workbench-As-Of": "2025-03-04T14:59:59+08:00"}
            for method, suffix in requests:
                with self.subTest(suffix=suffix, when="回放时点之前"):
                    response = client.request(method, f"/announcements/{announcement_id}{suffix}?prompt_version=t",
                                              headers=before)
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.headers["cache-control"], "no-store")
            gateway.assert_not_called()
            listed = client.get(f"/announcements?q={self.tag}&security_code=000000", headers=before).json()["items"]
            self.assertNotIn(announcement_id, [item["announcement_id"] for item in listed])
            for headers in ({"X-Workbench-As-Of": "2025-03-04"}, {}):
                for method, suffix in requests:
                    with self.subTest(suffix=suffix, headers=headers):
                        response = client.request(
                            method, f"/announcements/{announcement_id}{suffix}?prompt_version=t", headers=headers)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.headers["cache-control"], "no-store")
            # 第一次已入库；再抽出不一样的值时，库里的和这次的分开给（审查第 4 条）。
            fields["stage"] = {"page": 1, "value": "回购", "quote": "回购不超过1万元"}
            body = client.post(f"/announcements/{announcement_id}/extract?prompt_version=t").json()
            self.assertEqual((body["inserted"], body["fields"]["stage"], body["fields"]["amount_upper"]),
                             (False, "回购", "10000"))
            self.assertEqual((body["stored"]["fields"]["stage"], body["stored"]["fields"]["amount_upper"]),
                             (None, "10000"))
            self.assertEqual(body["stored"]["differs"], ["stage"])
            self.assertEqual(body["stored"]["evidence"]["amount_upper"]["quote"], "回购不超过1万元")
        self.as_role("ro_analyst")
        self.denied("SELECT * FROM fn_buyback_event_stored('x', 'y', 'z')")

    def test_alert_dedup_is_enforced_by_the_database_even_for_raw_and_concurrent_inserts(self):
        key = f"k-{self.tag}"
        insert = "INSERT INTO alerts (level, source, title, dedup_key) VALUES ('info', 't', %s, %s) RETURNING id"
        first = self.one(insert, ("一", key))
        self.assertIsNotNone(first)
        self.assertIsNone(self.one(insert, ("二", key)))
        self.assertIsNotNone(self.one(insert, ("没有去重键的不管", None)))
        self.assertIsNotNone(self.one(insert, ("没有去重键的不管", None)))
        # 另一条连接同时发同一个 key：必须排队等这边的事务结束，插不出第二条。
        other = self.psycopg.connect(self.url)
        self.addCleanup(other.close)
        other.execute("SET LOCAL ROLE fw_app")
        other.execute("SET LOCAL lock_timeout = '300ms'")
        other.execute(insert, ("别的 key 不受影响", key + "-other"))
        with self.assertRaises(self.psycopg.errors.LockNotAvailable):
            other.execute(insert, ("三", key))
        other.rollback()
        alerts.ack(first["id"], conn=self.conn)
        self.assertIsNotNone(self.one(insert, ("确认之后可以再发", key)))
        self.assertEqual(self.one("SELECT count(*) AS n FROM alerts WHERE dedup_key = %s", (key,))["n"], 2)

    def test_polling_reads_from_the_cursor_upwards_without_gaps(self):
        ids = [alerts.fire("info", "t", f"{self.tag}-{n}", conn=self.conn)["id"] for n in range(5)]
        seen, cursor = [], ids[0] - 1
        while page := alerts.read(active=True, after_id=cursor, limit=2, oldest_first=True, conn=self.conn):
            mine = [row["id"] for row in page]
            self.assertEqual(mine, sorted(mine))
            seen += mine
            cursor = mine[-1]
        self.assertEqual([number for number in seen if number in ids], ids)
        newest = alerts.read(active=True, limit=2, conn=self.conn)
        self.assertEqual([row["id"] for row in newest], sorted((row["id"] for row in newest), reverse=True))

    def test_non_finite_numbers_cannot_enter_append_only_tables(self):
        for bad in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(bad=bad):
                self.denied(f"INSERT INTO effect_metrics (stage, metric, value) VALUES ('extract', 'x', '{bad}')",
                            self.psycopg.errors.CheckViolation)
        announcement_id = self.announce(datetime(2025, 3, 4, 15, tzinfo=SHANGHAI))
        for column in ("amount_lower", "amount_upper", "price_cap", "repurchased_amount"):
            for bad in ("NaN", "Infinity"):
                with self.subTest(column=column, bad=bad):
                    self.denied(f"""
                        INSERT INTO pit_buyback_events (announcement_id, security_code, prompt_version, model,
                                                        evidence, {column})
                        VALUES ('{announcement_id}', '000000.SZ', 'v1', '示例', '{{}}', '{bad}')
                    """, self.psycopg.errors.CheckViolation)
