"""实验页后端的离线测试：旁听请求和返回、密钥打码、一致率、汇总、单价表、接口。网关和数据库用替身。"""

import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend import main
from backend.buyback import FIELDS
from backend.common import llm
from backend.lab import api, capture, pricing, service

KEY = "sk-xxxxxxxxxxxxWXYZ"  # 假的，只为测打码
USAGE = {"prompt_tokens": 31, "completion_tokens": 23,
         "prompt_tokens_details": {"cached_tokens": 16}}


def sse(*chunks):
    lines = "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks)
    return (lines + "data: [DONE]\n\n").encode()


def delta(**fields):
    return {"id": "c-1", "model": "buyback", "choices": [{"index": 0, "delta": fields, "finish_reason": None}]}


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.reply = lambda request: httpx.Response(200, json={
            "model": "buyback", "choices": [{"finish_reason": "stop", "message": {"content": "收到"}}],
            "usage": USAGE})
        env = {"LITELLM_API_KEY": KEY, "LITELLM_BASE_URL": "http://gateway.invalid/v1"}
        for item in (patch.dict(os.environ, env),
                     patch.object(llm, "TRANSPORT", httpx.MockTransport(lambda request: self.reply(request))),
                     patch.object(llm, "_record", lambda row: None)):
            item.start()
            self.addCleanup(item.stop)

    def test_request_and_response_are_kept_with_the_key_masked(self):
        with capture.capture() as records:
            llm.chat([{"role": "user", "content": "你好"}], route="buyback", purpose="test")
        self.assertEqual(len(records), 1)
        request, response = records[0]["request"], records[0]["response"]
        self.assertEqual(request["headers"]["authorization"], "Bearer sk-****WXYZ")
        self.assertNotIn(KEY, json.dumps(records, ensure_ascii=False))
        self.assertEqual(list(request["body"])[:2], ["model", "messages"])
        self.assertEqual((response["status"], response["stream"]), (200, False))
        self.assertEqual(response["body"]["usage"], USAGE)
        self.assertEqual(service._cached_tokens(response), 16)

    def test_calls_outside_the_block_are_not_recorded(self):
        with capture.capture() as records:
            pass
        llm.chat([{"role": "user", "content": "你好"}], route="buyback", purpose="test")
        self.assertEqual(records, [])

    def test_stream_keeps_raw_chunks_and_an_assembled_view(self):
        self.reply = lambda request: httpx.Response(
            200, headers={"content-type": "text/event-stream"},
            content=sse(delta(reasoning_content="想"), delta(content="收"), delta(content="到"),
                        {**delta(), "usage": USAGE}))
        with capture.capture() as records:
            result = llm.chat([{"role": "user", "content": "你好"}], route="buyback", purpose="test",
                              stream=True, thinking=True)
        response = records[0]["response"]
        self.assertEqual(result.text, "收到")
        self.assertTrue(response["stream"])
        self.assertEqual(len(response["chunks"]), 4)
        message = response["assembled"]["choices"][0]["message"]
        self.assertEqual((message["content"], message["reasoning_content"]), ("收到", "想"))
        self.assertEqual(response["assembled"]["usage"], USAGE)
        self.assertTrue(records[0]["request"]["body"]["stream"])

    def test_gateway_refusals_keep_their_original_status_and_message(self):
        for status, kind in ((429, "throttling_error"), (422, "budget_exceeded")):
            with self.subTest(status=status):
                self.reply = lambda request, status=status, kind=kind: httpx.Response(
                    status, json={"error": {"message": "示例说明", "type": kind, "code": str(status)}})
                with capture.capture() as records, self.assertRaises(llm.LLMError):
                    llm.chat([{"role": "user", "content": "你好"}], route="buyback", purpose="test")
                self.assertEqual(records[0]["response"]["status"], status)
                self.assertEqual(records[0]["response"]["body"]["error"]["type"], kind)


def run(seq, answer, status="ok", **extra):
    return {"id": seq, "seq": seq, "status": status, "http_status": 200 if status == "ok" else 429,
            "answer": answer, "input_tokens": 100, "output_tokens": 20, "reasoning_tokens": 0,
            "cached_tokens": 0, "cost_usd": "0.002", "ttft_ms": 900 + seq, "total_ms": 8000 + seq,
            "verified": True, "evidence": {}, **extra}


class SummaryTests(unittest.TestCase):
    def answers(self, **changed):
        base = dict.fromkeys(FIELDS)
        base["stage"] = {"value": "预案", "page": 1, "quote": "回购预案"}
        return {**base, **changed}

    def test_consistency_compares_values_only(self):
        other_quote = {"value": "预案", "page": 2, "quote": "另一处的预案"}
        runs = [run(1, self.answers()), run(2, self.answers(stage=other_quote)),
                run(3, self.answers(purpose={"value": "注销", "page": 1, "quote": "用于注销"})),
                run(4, None, status="rate_limited")]
        result = service.consistency(runs)
        self.assertEqual((result["compared_runs"], result["same"], result["total"]), (3, 7, 8))
        differing = [item["field"] for item in result["fields"] if not item["same"]]
        self.assertEqual(differing, ["purpose"])
        self.assertEqual(result["ratio"], 0.875)

    def test_one_run_cannot_be_compared(self):
        result = service.consistency([run(1, self.answers())])
        self.assertIsNone(result["same"])
        self.assertIsNone(result["ratio"])

    def test_summary_averages_successful_runs_only(self):
        summary = service.summarize("repeat", [run(1, self.answers()), run(2, self.answers()),
                                               run(3, None, status="rate_limited", cost_usd=None)])
        self.assertEqual((summary["done"], summary["ok"]), (3, 2))
        self.assertEqual((summary["cost_usd"], summary["ttft_ms"]), (0.002, 902))
        self.assertEqual(summary["statuses"][2]["http_status"], 429)

    def test_spot_summary_counts_checks_and_verdicts(self):
        good = {"value": "1万元", "verified": True}
        bad = {"value": "2万元", "verified": False}
        runs = [run(1, self.answers(), evidence={"amount_upper": good, "stage": good, "purpose": None}),
                run(2, self.answers(), verified=False, evidence={"amount_upper": bad})]
        summary = service.summarize("spot", runs, {"1": {"stage": "right", "purpose": "wrong"},
                                                  "2": {"stage": "right"}})
        self.assertEqual((summary["verified"], summary["filled"], summary["filled_verified"]), (1, 3, 2))
        self.assertEqual((summary["cells"], summary["judged"], summary["right"], summary["wrong"]),
                         (16, 3, 2, 1))


class PricingTests(unittest.TestCase):
    def test_defaults_are_valid_and_cover_five_models(self):
        cleaned = pricing.validate(pricing.DEFAULTS)
        self.assertEqual(len(cleaned["models"]), 5)
        self.assertEqual(cleaned["currency"], "CNY")
        self.assertTrue(cleaned["priced_on"])

    def test_bad_numbers_are_refused_with_a_plain_reason(self):
        for change in ({"usd_cny": 0}, {"usd_cny": "abc"},
                       {"models": [{"model": "x", "input": -1, "output": 1}]},
                       {"volumes": [{"label": "全读", "count": 0}]}):
            with self.subTest(change=change), self.assertRaises(pricing.BadSettings):
                pricing.validate({**pricing.DEFAULTS, **change})


class LabApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)

    def test_repeat_needs_an_archived_announcement(self):
        self.assertEqual(self.client.post("/lab/batches", json={"kind": "repeat"}).status_code, 422)
        with patch.object(api, "load_announcement", return_value=None):
            self.assertEqual(self.client.post(
                "/lab/batches", json={"kind": "repeat", "announcement_id": "demo-1"}).status_code, 404)
        item = {"sha256": None, "security_name": "示例公司", "title": "回购方案"}
        with patch.object(api, "load_announcement", return_value=item):
            response = self.client.post("/lab/batches", json={"kind": "repeat", "announcement_id": "demo-1"})
        self.assertEqual(response.status_code, 409)

    def test_repeat_batch_keeps_the_switches(self):
        item = {"sha256": "a" * 64, "security_name": "示例公司", "title": "回购方案"}
        with patch.object(api, "load_announcement", return_value=item), \
                patch.object(service, "create_batch", return_value="b" * 32) as create, \
                patch.object(service, "read_batch", return_value={"id": "b" * 32}):
            response = self.client.post("/lab/batches", json={
                "kind": "repeat", "announcement_id": "demo-1", "n": 3, "prompt_version": "ref",
                "route": "buyback-deepseek", "thinking": True, "temperature": 0.2})
        self.assertEqual(response.status_code, 201)
        kind, params = create.call_args.args
        self.assertEqual(kind, "repeat")
        self.assertEqual((params["route"], params["thinking"], params["temperature"], params["n"]),
                         ("buyback-deepseek", True, 0.2, 3))
        self.assertEqual(params["title"], "示例公司：回购方案")

    def test_run_passes_the_request_trace_id_and_reports_lab_errors(self):
        with patch.object(service, "run_once", return_value={"seq": 1}) as run_once:
            response = self.client.post(f"/lab/batches/{'b' * 32}/runs", json={"seq": 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(run_once.call_args.kwargs["trace_id"], response.headers["X-Request-ID"])
        with patch.object(service, "run_once", side_effect=service.LabError(404, "找不到这组实验")):
            response = self.client.post(f"/lab/batches/{'b' * 32}/runs", json={"seq": 1})
        self.assertEqual((response.status_code, response.json()["detail"]), (404, "找不到这组实验"))

    def test_config_lists_routes_and_the_trace_viewer(self):
        with patch.dict(os.environ, {"PHOENIX_PUBLIC_URL": "http://localhost:6006/"}):
            body = self.client.get("/lab/config").json()
        self.assertEqual(body["phoenix_url"], "http://localhost:6006")
        self.assertIn("buyback", [item["route"] for item in body["routes"]])
