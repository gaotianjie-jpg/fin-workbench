"""公共层的离线测试：请求上下文、数据库入口、路由自动注册、公共接口的参数把关、通知器。"""

import importlib.util
import os
import sys
import unittest
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from backend import main
from backend.common import alerts, api, db, effects, feedback, prompts, routers
from backend.common.context import Context, parse_as_of

SHANGHAI = timezone(timedelta(hours=8))


class ContextTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.middleware("http")(main.trace_request)

        @app.get("/who")
        def who(ctx: Context):
            return {"role": ctx.role, "as_of": ctx.as_of and ctx.as_of.isoformat(),
                    "trace_id": ctx.trace_id, "replaying": ctx.replaying}

        self.client = TestClient(app)

    def test_date_means_close_of_that_day_in_shanghai(self):
        self.assertEqual(parse_as_of("2025-03-04"), datetime(2025, 3, 4, 15, tzinfo=SHANGHAI))
        self.assertEqual(parse_as_of("2025-03-04T09:30:00+08:00"), datetime(2025, 3, 4, 9, 30, tzinfo=SHANGHAI))
        self.assertEqual(parse_as_of("2025-03-04T01:30:00Z"), datetime(2025, 3, 4, 1, 30, tzinfo=UTC))
        self.assertIsNone(parse_as_of(None))
        self.assertIsNone(parse_as_of("  "))
        for bad in ("2025-03-04T09:30:00", "2025-02-30", "昨天", "2025/03/04"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_as_of(bad)

    def test_defaults_headers_and_trace(self):
        body = self.client.get("/who").json()
        self.assertEqual((body["role"], body["as_of"], body["replaying"]), ("research", None, False))
        self.assertRegex(body["trace_id"], "^[0-9a-f]{32}$")
        trace = "ab" * 16
        response = self.client.get("/who", headers={
            "X-Workbench-Role": "compliance", "X-Workbench-As-Of": "2025-03-04", "X-Request-ID": trace})
        self.assertEqual(response.json(), {"role": "compliance", "as_of": "2025-03-04T15:00:00+08:00",
                                           "trace_id": trace, "replaying": True})
        self.assertEqual(response.headers["X-Request-ID"], trace)
        # 形状不对的追踪编号不沿用，免得把任意文本带进网关的 traceparent。
        self.assertNotEqual(self.client.get("/who", headers={"X-Request-ID": "x" * 32}).json()["trace_id"],
                            "x" * 32)

    def test_bad_role_or_time_is_400(self):
        for headers in ({"X-Workbench-Role": "boss"}, {"X-Workbench-As-Of": "2025-03-04T10:00:00"},
                        {"X-Workbench-As-Of": "tomorrow"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get("/who", headers=headers).status_code, 400)


class DbTests(unittest.TestCase):
    def test_identities_read_their_own_environment_variable(self):
        env = {"DATABASE_URL": "postgresql://app@db.invalid/w", "ANALYST_DATABASE_URL": "postgresql://ro@db.invalid/w"}
        with patch.dict(os.environ, env), patch.object(db.psycopg, "connect") as connect:
            db.connect()
            db.connect("analyst", autocommit=True)
        self.assertEqual([call.args[0] for call in connect.call_args_list], list(env.values()))
        self.assertTrue(connect.call_args.kwargs["autocommit"])
        with self.assertRaises(ValueError):
            db.connect("owner")

    def test_session_sets_role_time_and_trace_for_the_transaction(self):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        moment = datetime(2025, 3, 4, 15, tzinfo=SHANGHAI)
        with patch.object(db, "connect", return_value=conn) as connect:
            with db.session(role="compliance", as_of=moment, trace_id="t") as inside:
                self.assertIs(inside, conn)
            with db.session():
                pass
        connect.assert_called_with("app")
        calls = [call.args for call in conn.execute.call_args_list]
        self.assertEqual(calls[:3], [
            ("SELECT set_config(%s, %s, true)", ("app.role", "compliance")),
            ("SELECT set_config(%s, %s, true)", ("app.as_of", "2025-03-04T15:00:00+08:00")),
            ("SELECT set_config(%s, %s, true)", ("app.trace_id", "t")),
        ])
        self.assertEqual([args[1] for args in calls[3:]],
                         [("app.role", "research"), ("app.as_of", ""), ("app.trace_id", "")])

    def test_unknown_role_and_naive_time_are_rejected(self):
        conn = MagicMock()
        with self.assertRaises(ValueError):
            db.apply_context(conn, role="boss")
        with self.assertRaises(ValueError):
            db.apply_context(conn, role="research", as_of=datetime(2025, 3, 4))
        conn.execute.assert_not_called()


class RouterTests(unittest.TestCase):
    def test_discovers_exported_routers_in_name_order(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "fwpkg"
            for name, source in (("beta", "from fastapi import APIRouter\nrouter = APIRouter()\n"),
                                 ("alpha", "from fastapi import APIRouter\nrouter = APIRouter()\n"),
                                 ("gamma", "router = None\n")):
                (root / name).mkdir(parents=True)
                (root / name / "__init__.py").touch()
                (root / name / "api.py").write_text(source)
            (root / "__init__.py").touch()
            (root / "delta").mkdir()
            sys.path.insert(0, folder)
            self.addCleanup(sys.path.remove, folder)
            self.addCleanup(lambda: [sys.modules.pop(k) for k in list(sys.modules) if k.startswith("fwpkg")])
            found = routers.discover(root, "fwpkg")
        self.assertEqual([name for name, _ in found], ["alpha", "beta"])
        self.assertTrue(all(isinstance(router, APIRouter) for _, router in found))

    def test_app_mounts_every_domain_without_editing_main(self):
        paths = main.app.openapi()["paths"]
        for path in ("/announcements", "/announcements/{announcement_id}",
                     "/announcements/{announcement_id}/pdf", "/announcements/{announcement_id}/pages",
                     "/announcements/{announcement_id}/extract", "/effects", "/feedback", "/llm/calls",
                     "/llm/stats", "/prompts/{name}", "/prompts/{name}/{version}", "/alerts",
                     "/alerts/{alert_id}/ack", "/health", "/health/db", "/spend/today"):
            self.assertIn(path, paths)
        self.assertEqual(main.DOMAINS, sorted(main.DOMAINS))
        self.assertLessEqual({"catalog", "common", "extraction"}, set(main.DOMAINS))


class CommonApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_effects_filters_and_shape(self):
        point = {"id": 1, "value": Decimal("92.5"), "unit": "%", "version": "ref", "lesson": 2,
                 "sample_size": 24, "note": None, "recorded_at": datetime(2026, 12, 10, tzinfo=UTC)}
        item = {"stage": "extract", "metric": "整份核对通过率", "unit": "%", "latest": point, "history": [point]}
        with patch.object(api.effects, "read", return_value=[item]) as read:
            body = self.client.get("/effects?stage=extract&lesson=2").json()
        read.assert_called_once_with(stage="extract", lesson=2, history=20)
        self.assertEqual(body["items"][0]["latest"]["value"], 92.5)
        self.assertEqual(body["stages"], list(effects.STAGES))
        self.assertEqual(self.client.get("/effects?lesson=100").status_code, 422)

    def test_effect_value_must_be_a_number(self):
        for bad in ("92", None, True):
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                effects.record("extract", "通过率", bad)

    def test_feedback_takes_role_from_header_and_validates_verdict(self):
        saved = {"id": 7, "verdict": "wrong"}
        with patch.object(api.feedback, "record", return_value=saved) as record:
            response = self.client.post("/feedback", headers={"X-Workbench-Role": "compliance"}, json={
                "object_type": "buyback_event_field", "object_id": "demo-1", "field": "amount_upper",
                "verdict": "wrong", "note": "单位错了", "context": {"prompt_version": "ref"}})
        self.assertEqual((response.status_code, response.json()), (201, saved))
        args, options = record.call_args
        self.assertEqual(args, ("buyback_event_field", "demo-1", "wrong"))
        self.assertEqual((options["field"], options["role"], options["context"]),
                         ("amount_upper", "compliance", {"prompt_version": "ref"}))
        self.assertEqual(options["trace_id"], response.headers["X-Request-ID"])
        for body in ({"object_type": "x", "object_id": "1", "verdict": "maybe"},
                     {"object_type": "Bad Type", "object_id": "1", "verdict": "right"},
                     {"object_type": "x", "object_id": "", "verdict": "right"}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/feedback", json=body).status_code, 422)
        with self.assertRaises(ValueError):
            feedback.record("x", "1", "对")

    def test_alert_inputs_are_checked(self):
        with patch.object(api.alerts, "fire", return_value={"id": 1, "created": True}) as fire:
            ok = self.client.post("/alerts", json={"level": "critical", "source": "gateway", "title": "预算用尽"})
        self.assertEqual(ok.status_code, 201)
        fire.assert_called_once_with("critical", "gateway", "预算用尽", detail=None, dedup_key=None)
        self.assertEqual(self.client.post("/alerts", json={"level": "panic", "source": "x", "title": "y"}).status_code, 422)
        with self.assertRaises(ValueError):
            alerts.fire("panic", "x", "y")
        with patch.object(api.alerts, "ack", return_value=None) as ack:
            self.assertEqual(self.client.post("/alerts/9/ack").status_code, 404)
        ack.assert_called_once_with(9, role="research", note=None)
        with patch.object(api.alerts, "read", return_value=[]) as read:
            self.client.get("/alerts?active=1&after_id=3")
        read.assert_called_once_with(active=True, after_id=3, limit=50, oldest_first=True)


class PromptTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "buyback_extract").mkdir()
        (root / "kb_qa").mkdir()
        (root / "buyback_extract" / "v1.md").write_text("【占位】第 2 课写", encoding="utf-8")
        (root / "buyback_extract" / "ref.md").write_text("参考版正文\n", encoding="utf-8")
        (root / "kb_qa" / "v1.md").write_text("", encoding="utf-8")
        self.rows = {}
        for item in (patch.dict(os.environ, {"PROMPTS_DIR": folder.name}),
                     patch.object(prompts, "_run", side_effect=self.fake_run)):
            item.start()
            self.addCleanup(item.stop)

    def fake_run(self, conn, query, values, *, one=False):
        if one:
            return self.rows.get(values)
        return [{"version": version, "note": None, "role_code": "research", "created_at": None,
                 "length": len(row["body"])} for (name, version), row in self.rows.items() if name == values[0]]

    def test_database_wins_then_file_then_named_errors(self):
        self.assertEqual(prompts.get("buyback_extract", "ref").body, "参考版正文")
        self.assertEqual(prompts.get("buyback_extract", "ref").source, "file")
        with self.assertRaises(prompts.PromptUnavailable) as caught:
            prompts.get("buyback_extract", "v1")
        self.assertEqual((caught.exception.status_code, caught.exception.detail),
                         (409, "请先完成第 2 课的回购抽取提示词"))
        self.rows[("buyback_extract", "v1")] = {
            "name": "buyback_extract", "version": "v1", "body": "学员写的", "note": "初稿",
            "role_code": "research", "created_at": None}
        saved = prompts.get("buyback_extract", "v1")
        self.assertEqual((saved.body, saved.source, saved.note), ("学员写的", "db", "初稿"))
        for name, version, status in (("buyback_extract", "v9", 404), ("kb_qa", "v1", 409),
                                      ("buyback_extract", "../v1", 400), ("Bad-Name", "v1", 400),
                                      ("nothing", "v1", 404)):
            with self.subTest(name=name, version=version), self.assertRaises(prompts.PromptUnavailable) as caught:
                prompts.get(name, version)
            self.assertEqual(caught.exception.status_code, status)

    def test_versions_merge_database_and_files(self):
        self.rows[("buyback_extract", "v1")] = {"body": "学员写的"}
        listed = prompts.versions("buyback_extract")
        self.assertEqual([(item["version"], item["source"], item["placeholder"]) for item in listed],
                         [("v1", "db", False), ("ref", "file", False)])
        self.assertEqual(prompts.versions("kb_qa")[0]["placeholder"], True)
        self.assertEqual(prompts.versions("nothing"), [])

    def test_api_maps_errors_and_rejects_empty_body(self):
        client = TestClient(main.app)
        self.assertEqual(client.get("/prompts/buyback_extract/v1").status_code, 409)
        self.assertEqual(client.get("/prompts/buyback_extract/ref").json()["body"], "参考版正文")
        self.assertEqual(len(client.get("/prompts/buyback_extract").json()["versions"]), 2)
        self.assertEqual(client.post("/prompts/buyback_extract", json={"body": ""}).status_code, 422)
        for body in ("   ", "【占位】还没写"):
            with self.subTest(body=body), self.assertRaises(prompts.PromptUnavailable):
                prompts.save("buyback_extract", body)


class NotifierTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "scripts" / "notifier.py"
        spec = importlib.util.spec_from_file_location("fw_notifier", path)
        self.notifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.notifier)

    def test_poll_sends_new_alerts_oldest_first_and_advances(self):
        alerts_now = [{"id": 5, "level": "critical", "source": "gateway", "title": "预算用尽", "detail": None},
                      {"id": 4, "level": "warning", "source": "ingest", "title": "采集失败", "detail": "重试 3 次"}]
        sent, asked = [], []

        def read(backend, after_id):
            asked.append((backend, after_id))
            return [item for item in alerts_now if item["id"] > after_id]

        last = self.notifier.poll("http://b", 0, send=sent.append, read=read)
        self.assertEqual(([item["id"] for item in sent], last), ([4, 5], 5))
        self.assertEqual(self.notifier.poll("http://b", last, send=sent.append, read=read), 5)
        # 每轮重新扫描未确认记录，靠发送记录去重，迟提交的小编号也能发现。
        self.assertEqual((len(sent), asked), (2, [("http://b", 0), ("http://b", 5)] * 2))

    def test_notification_text_is_passed_as_arguments_not_script(self):
        alert = {"id": 1, "level": "warning", "source": "dev", "title": '带"引号"的标题', "detail": "详情"}
        with patch.object(self.notifier.subprocess, "run") as run:
            self.notifier.notify(alert)
        command = run.call_args.args[0]
        self.assertEqual(command[0], "osascript")
        script = " ".join(command[:-3])
        self.assertNotIn("引号", script)
        self.assertEqual(command[-3:], ["工作台告警 · 警告", "详情", '带"引号"的标题（dev）'])


class ReviewPromptTests(unittest.TestCase):
    """审查第 9 条：第 2 课的 v1 还没写时，不管文件在不在，都报同一句话。"""

    def lookup(self, prepare):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            prepare(root)
            with patch.dict(os.environ, {"PROMPTS_DIR": str(root / "prompts")}), \
                    patch.object(prompts, "_run", return_value=None):
                try:
                    return prompts.get("buyback_extract", "v1").body
                except prompts.PromptUnavailable as error:
                    return error.status_code, error.detail

    def test_missing_empty_and_placeholder_files_all_ask_for_lesson_two(self):
        def write(text):
            def prepare(root):
                (root / "prompts" / "buyback_extract").mkdir(parents=True)
                (root / "prompts" / "buyback_extract" / "v1.md").write_text(text, encoding="utf-8")
            return prepare

        cases = {
            "提示词目录不存在": lambda root: None,
            "目录在、文件不在": lambda root: (root / "prompts" / "buyback_extract").mkdir(parents=True),
            "空文件": write(""), "只有空白": write("  \n"), "占位": write("【占位】第 2 课写"),
        }
        for label, prepare in cases.items():
            with self.subTest(label):
                self.assertEqual(self.lookup(prepare), (409, "请先完成第 2 课的回购抽取提示词"))
        self.assertEqual(self.lookup(write("学员写的正文")), "学员写的正文")

    def test_other_names_and_versions_still_say_not_found(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"PROMPTS_DIR": folder}), \
                patch.object(prompts, "_run", return_value=None):
            for name, version in (("buyback_extract", "v9"), ("kb_qa", "v1")):
                with self.subTest(name=name, version=version), self.assertRaises(prompts.PromptUnavailable) as caught:
                    prompts.get(name, version)
                self.assertEqual(caught.exception.status_code, 404)


class ReviewAlertTests(unittest.TestCase):
    """审查第 10 条：轮询从游标之后按编号从小到大取，一条都不跳。"""

    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "scripts" / "notifier.py"
        spec = importlib.util.spec_from_file_location("fw_notifier_review", path)
        self.notifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.notifier)

    def test_backlog_larger_than_one_page_is_delivered_completely_and_in_order(self):
        backlog = [{"id": number, "level": "info", "source": "t", "title": str(number), "detail": None}
                   for number in range(1, 122)]

        def read(backend, after_id):  # 后端的约定：游标之后、从小到大、每次最多 50 条
            return [item for item in backlog if item["id"] > after_id][:50]

        sent = []
        last = self.notifier.poll("http://b", 0, send=sent.append, read=read)
        self.assertEqual(([item["id"] for item in sent], last), (list(range(1, 122)), 121))
        self.assertEqual(self.notifier.poll("http://b", last, send=sent.append, read=read), 121)
        self.assertEqual(len(sent), 121)

    def test_notifier_asks_for_alerts_after_its_cursor(self):
        with patch.object(self.notifier, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b'{"items": []}'
            self.notifier.fetch("http://b/", 7)
        self.assertEqual(urlopen.call_args.args[0], "http://b/alerts?active=1&after_id=7&limit=50")

    def test_polling_api_reads_oldest_first_and_plain_listing_stays_newest_first(self):
        client = TestClient(main.app)
        with patch.object(api.alerts, "read", return_value=[]) as read:
            client.get("/alerts?active=1&after_id=0")
            client.get("/alerts?active=1&after_id=7&limit=50")
            client.get("/alerts?active=1&limit=20")
        self.assertEqual([call.kwargs for call in read.call_args_list], [
            {"active": True, "after_id": 0, "limit": 50, "oldest_first": True},
            {"active": True, "after_id": 7, "limit": 50, "oldest_first": True},
            {"active": True, "after_id": 0, "limit": 20, "oldest_first": False},
        ])


class ReviewEffectTests(unittest.TestCase):
    """审查第 11 条：脏值进不去；万一库里有，读的时候也不炸。"""

    def test_non_finite_values_are_refused_before_the_insert(self):
        conn = MagicMock()
        for bad in (float("nan"), float("inf"), float("-inf"), Decimal("NaN"), Decimal("Infinity"), Decimal("sNaN")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                effects.record("extract", "通过率", bad, conn=conn)
        conn.execute.assert_not_called()

    def test_effect_magnitude_and_scale_are_checked_before_insert(self):
        conn = MagicMock()
        for bad in (Decimal("1" + "0" * 390 + ".5"), 10**18, Decimal("-1e18"),
                    Decimal("1e-13")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                effects.record("extract", "耗时", bad, conn=conn)
        conn.execute.assert_not_called()
        for good in (Decimal("999999999999999999.999999999999"), Decimal("1.0000000000000")):
            effects.record("extract", "耗时", good, conn=conn)
        self.assertEqual(conn.execute.call_count, 2)

    def test_valid_effect_with_redundant_zeros_fits_database_scale(self):
        conn = MagicMock()
        for value in (Decimal("1." + "0" * 20000), Decimal("0e-20000"),
                      Decimal("999999999999999999.9999999999990")):
            effects.record("extract", "耗时", value, conn=conn)
            stored = conn.execute.call_args.args[1][2]
            self.assertEqual(stored, value)
            self.assertGreaterEqual(stored.as_tuple().exponent, -12)

    def test_reading_a_bad_row_does_not_take_the_endpoint_down(self):
        row = {"id": 1, "stage": "extract", "metric": "坏指标", "unit": "%", "version": "", "lesson": None,
               "sample_size": None, "note": None, "recorded_at": datetime(2026, 12, 10, tzinfo=UTC)}
        rows = [{**row, "id": 4, "value": Decimal("1" + "0" * 390 + ".5")},
                {**row, "id": 3, "value": Decimal("NaN")}, {**row, "id": 2, "value": Decimal("Infinity")},
                {**row, "id": 1, "value": Decimal("91.7")}]
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = rows
        with patch.object(api.effects.db, "connect") as connect:
            connect.return_value.__enter__.return_value = conn
            response = TestClient(main.app).get("/effects")
        self.assertEqual(response.status_code, 200)
        (item,) = response.json()["items"]
        self.assertEqual((item["latest"]["value"], item["latest"]["invalid"]), (None, True))
        self.assertEqual([point["value"] for point in item["history"]], [None, None, None, 91.7])
        self.assertNotIn("invalid", item["history"][3])

    def test_model_call_listings_survive_bad_numbers_too(self):
        bad = [{"id": 1, "purpose": "qa", "cost_usd": Decimal("NaN"), "cost_avg": Decimal("Infinity"),
                "cost_total": Decimal("1" + "0" * 390 + ".5"), "total_ms": 5}]
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [dict(bad[0])]
        client = TestClient(main.app)
        with patch.object(api.db, "connect") as connect:
            connect.return_value.__enter__.return_value = conn
            calls = client.get("/llm/calls")
        with patch.object(api.llm, "stats", return_value=[dict(bad[0])]):
            stats = client.get("/llm/stats")
        for response in (calls, stats):
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.json()["items"][0]["cost_total"])
            self.assertEqual((response.json()["items"][0]["cost_usd"], response.json()["items"][0]["total_ms"]), (None, 5))

    def test_sample_cost_average_only_counts_calls_with_a_known_cost(self):
        from types import SimpleNamespace

        from backend.extraction.__main__ import summarize

        def run(cost, tokens, verified=True):
            return SimpleNamespace(verified=verified, raw_verified=verified, cost_usd=cost, total_ms=1000,
                                   input_tokens=tokens, output_tokens=tokens, evidence={"stage": {"verified": verified}})

        summary = summarize([run(Decimal("0.002"), 100), run(None, None), run(Decimal("0.004"), 300, False)])
        self.assertEqual((summary["done"], summary["passed"], summary["cost_known"]), (3, 2, 2))
        self.assertAlmostEqual(summary["cost_avg"], 0.003)
        self.assertEqual((summary["input_avg"], summary["tokens_known"]), (200, 2))
        blank = summarize([run(None, None)])
        self.assertEqual((blank["cost_avg"], blank["cost_known"], blank["input_avg"]), (None, 0, None))


class ReviewMigrationTests(unittest.TestCase):
    """审查第 13 条：合进主分支的迁移永远只有一个头。"""

    ROOT = Path(__file__).resolve().parents[1]

    def test_repository_has_exactly_one_migration_head(self):
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        config = Config(str(self.ROOT / "alembic.ini"))
        heads = ScriptDirectory.from_config(config).get_heads()
        self.assertEqual(len(heads), 1, f"迁移有多个头 {heads}：把 down_revision 接成一条链")

    def test_dev_database_script_does_not_paper_over_multiple_heads(self):
        script = (self.ROOT / "scripts" / "dev_db.sh").read_text(encoding="utf-8")
        self.assertNotIn("upgrade heads", script)
        self.assertIn("迁移有多个头", script)


class ReviewCacheTests(unittest.TestCase):
    """审查第 3 条：内容随岗位或回放时点变的响应一律不许缓存。"""

    def test_every_backend_response_says_no_store(self):
        client = TestClient(main.app)
        with patch.object(api.alerts, "read", return_value=[]), patch.object(api.effects, "read", return_value=[]):
            for path in ("/health", "/alerts", "/effects", "/does-not-exist"):
                with self.subTest(path=path):
                    self.assertEqual(client.get(path).headers["cache-control"], "no-store")
