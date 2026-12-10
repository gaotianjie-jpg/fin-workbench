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
        read.assert_called_once_with(active=True, after_id=3, limit=50)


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
        self.assertEqual((len(sent), asked), (2, [("http://b", 0), ("http://b", 5)]))

    def test_notification_text_is_passed_as_arguments_not_script(self):
        alert = {"id": 1, "level": "warning", "source": "dev", "title": '带"引号"的标题', "detail": "详情"}
        with patch.object(self.notifier.subprocess, "run") as run:
            self.notifier.notify(alert)
        command = run.call_args.args[0]
        self.assertEqual(command[0], "osascript")
        script = " ".join(command[:-3])
        self.assertNotIn("引号", script)
        self.assertEqual(command[-3:], ["工作台告警 · 警告", "详情", '带"引号"的标题（dev）'])
