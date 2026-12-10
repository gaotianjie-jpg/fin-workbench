"""调模型封装的离线测试：网关用 httpx.MockTransport 顶替，记账函数换成收集器。"""

import json
import os
import unittest
from decimal import Decimal
from unittest.mock import patch

import httpx

from backend.common import llm

HEADERS = {
    "x-litellm-call-id": "call-1", "x-litellm-model-name": "dashscope/demo-plus",
    "x-litellm-response-cost": "1.5459999999999998e-05",
}


def completion(content, usage=None, **message):
    return {"model": "demo", "choices": [{"finish_reason": "stop",
                                          "message": {"role": "assistant", "content": content, **message}}],
            "usage": usage or {"prompt_tokens": 31, "completion_tokens": 23}}


def sse(*chunks):
    lines = "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks)
    return (lines + "data: [DONE]\n\n").encode()


def delta(**fields):
    return {"choices": [{"index": 0, "delta": fields, "finish_reason": None}]}


class LLMTests(unittest.TestCase):
    def setUp(self):
        self.rows, self.requests = [], []
        self.reply = lambda request: httpx.Response(200, headers=HEADERS, json=completion("你好"))

        def handler(request):
            self.requests.append(request)
            return self.reply(request)

        env = {"LITELLM_API_KEY": "sk-test", "LITELLM_BASE_URL": "http://gateway.invalid/v1"}
        for item in (patch.dict(os.environ, env),
                     patch.object(llm, "TRANSPORT", httpx.MockTransport(handler)),
                     patch.object(llm, "_record", self.rows.append)):
            item.start()
            self.addCleanup(item.stop)

    def body(self):
        return json.loads(self.requests[-1].content)

    def test_plain_call_records_tokens_cost_and_actual_model(self):
        trace = "a" * 32
        result = llm.chat([{"role": "user", "content": "问"}], route="demo", purpose="qa",
                          temperature=0.2, max_tokens=50, trace_id=trace)
        self.assertEqual(result.text, "你好")
        self.assertEqual(result.model, "dashscope/demo-plus")
        self.assertEqual((result.input_tokens, result.output_tokens, result.reasoning_tokens), (31, 23, 0))
        self.assertEqual(result.cost_usd, Decimal("0.00001546"))
        self.assertIsNone(result.ttft_ms)
        body = self.body()
        self.assertEqual(body["model"], "demo")
        self.assertIs(body["enable_thinking"], False)
        self.assertEqual((body["temperature"], body["max_tokens"]), (0.2, 50))
        self.assertNotIn("stream", body)
        headers = self.requests[-1].headers
        self.assertEqual(headers["x-request-id"], trace)
        self.assertRegex(headers["traceparent"], f"^00-{trace}-[0-9a-f]{{16}}-01$")
        self.assertEqual(headers["authorization"], "Bearer sk-test")
        (row,) = self.rows
        self.assertEqual((row["status"], row["purpose"], row["route"], row["model"]),
                         ("ok", "qa", "demo", "dashscope/demo-plus"))
        self.assertEqual((row["input_tokens"], row["output_tokens"], row["reasoning_tokens"]), (31, 23, 0))
        self.assertEqual(row["gateway_call_id"], "call-1")
        self.assertFalse(row["streamed"])

    def test_thinking_tokens_and_reasoning_text(self):
        usage = {"prompt_tokens": 19, "completion_tokens": 75,
                 "completion_tokens_details": {"reasoning_tokens": 72}}
        self.reply = lambda request: httpx.Response(
            200, headers=HEADERS, json=completion("2", usage, reasoning_content="先想一想"))
        result = llm.chat([{"role": "user", "content": "1+1"}], route="demo", purpose="qa", thinking=True)
        self.assertIs(self.body()["enable_thinking"], True)
        self.assertEqual((result.output_tokens, result.reasoning_tokens, result.reasoning), (75, 72, "先想一想"))
        self.assertTrue(self.rows[0]["thinking"])

    def test_json_mode_parses_and_bad_json_is_named_and_recorded(self):
        self.reply = lambda request: httpx.Response(200, headers=HEADERS, json=completion('{"甲": 1}'))
        result = llm.chat([{"role": "user", "content": "输出 JSON"}], route="demo", purpose="extract",
                          json_mode=True)
        self.assertEqual(result.data, {"甲": 1})
        self.assertEqual(self.body()["response_format"], {"type": "json_object"})
        self.reply = lambda request: httpx.Response(200, headers=HEADERS, json=completion("不是 JSON"))
        with self.assertRaises(llm.LLMBadResponse):
            llm.chat([{"role": "user", "content": "输出 JSON"}], route="demo", purpose="extract",
                     json_mode=True)
        self.assertEqual([row["status"] for row in self.rows], ["ok", "bad_response"])
        # 格式不对，钱已经花了，费用和 token 照记。
        self.assertEqual(self.rows[1]["cost_usd"], Decimal("0.00001546"))
        self.assertEqual(self.rows[1]["output_tokens"], 23)

    def test_gateway_failures_map_to_named_errors(self):
        def timeout(request):
            raise httpx.ReadTimeout("慢", request=request)

        def refused(request):
            raise httpx.ConnectError("连不上", request=request)

        budget = {"error": {"message": "Budget has been exceeded! Current cost: 6.1", "type": "budget_exceeded"}}
        cases = (
            (lambda r: httpx.Response(429, json={"error": {"message": "Rate limit"}}), llm.LLMRateLimited, 429),
            (lambda r: httpx.Response(400, json=budget), llm.LLMRateLimited, 429),
            (lambda r: httpx.Response(401, json={"error": {"message": "Invalid API key"}}),
             llm.LLMNotConfigured, 503),
            (lambda r: httpx.Response(500, text="boom"), llm.LLMGatewayError, 502),
            (lambda r: httpx.Response(200, json={"oops": 1}), llm.LLMBadResponse, 502),
            (timeout, llm.LLMTimeout, 504),
            (refused, llm.LLMGatewayError, 502),
        )
        for reply, error, status in cases:
            with self.subTest(error=error.__name__, status=status):
                self.reply = reply
                with self.assertRaises(error) as caught:
                    llm.chat([{"role": "user", "content": "问"}], route="demo", purpose="qa")
                self.assertEqual(caught.exception.status_code, status)
                self.assertEqual(self.rows[-1]["status"], error.status)
                self.assertIsInstance(caught.exception, llm.LLMError)
        self.assertEqual(len(self.rows), len(cases))

    def test_missing_key_is_reported_before_any_request(self):
        with patch.dict(os.environ, {"LITELLM_API_KEY": " "}), self.assertRaises(llm.LLMNotConfigured):
            llm.chat([{"role": "user", "content": "问"}], route="demo", purpose="qa")
        self.assertEqual(self.requests, [])
        self.assertEqual(self.rows[0]["status"], "not_configured")

    def test_purpose_and_route_are_required(self):
        for route, purpose in (("demo", ""), ("", "qa")):
            with self.assertRaises(ValueError):
                llm.chat([], route=route, purpose=purpose)

    def test_stream_yields_text_measures_first_token_and_takes_cost_from_last_chunk(self):
        usage = {"prompt_tokens": 19, "completion_tokens": 85,
                 "completion_tokens_details": {"reasoning_tokens": 81}, "cost": 0.0001436}
        stream_headers = {**HEADERS, "x-litellm-response-cost": "0.0", "content-type": "text/event-stream"}
        self.reply = lambda request: httpx.Response(200, headers=stream_headers, content=sse(
            delta(role="assistant", content="", reasoning_content=""),
            delta(reasoning_content="想", content=""), delta(reasoning_content="", content="答"),
            delta(content="案"), {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": None}], "usage": usage},
        ))
        running = llm.chat_stream([{"role": "user", "content": "问"}], route="demo", purpose="qa",
                                  thinking=True)
        self.assertEqual(list(running.events()), [("reasoning", "想"), ("text", "答"), ("text", "案")])
        result = running.result
        self.assertEqual((result.text, result.reasoning, result.finish_reason), ("答案", "想", "stop"))
        self.assertEqual(result.cost_usd, Decimal("0.0001436"))
        self.assertEqual((result.output_tokens, result.reasoning_tokens), (85, 81))
        self.assertIsNotNone(result.ttft_ms)
        self.assertLessEqual(result.ttft_ms, result.total_ms)
        body = self.body()
        self.assertIs(body["stream"], True)
        self.assertEqual(body["stream_options"], {"include_usage": True})
        (row,) = self.rows
        self.assertEqual((row["status"], row["streamed"], row["cost_usd"]), ("ok", True, Decimal("0.0001436")))
        self.assertEqual(row["ttft_ms"], result.ttft_ms)

    def test_chat_with_stream_collects_and_assembles_tool_calls(self):
        def call(index, **function):
            return delta(tool_calls=[{"index": index, **({"id": "t1"} if "name" in function else {}),
                                      "function": function}])

        self.reply = lambda request: httpx.Response(200, headers=HEADERS, content=sse(
            call(0, name="查行情", arguments='{"代码":'), call(0, arguments='"000000"}'),
            {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 7, "cost": 0.00001}},
        ))
        tools = [{"type": "function", "function": {"name": "查行情", "parameters": {}}}]
        result = llm.chat([{"role": "user", "content": "问"}], route="demo", purpose="agent",
                          stream=True, tools=tools)
        self.assertEqual(result.tool_calls, [{"id": "t1", "type": "function", "function": {
            "name": "查行情", "arguments": '{"代码":"000000"}'}}])
        self.assertIsNotNone(result.ttft_ms)
        self.assertEqual(self.body()["tools"], tools)

    def test_abandoned_stream_and_midstream_error_are_recorded(self):
        self.reply = lambda request: httpx.Response(200, headers=HEADERS, content=sse(
            delta(content="一"), delta(content="二")))
        events = llm.chat_stream([{"role": "user", "content": "问"}], route="demo", purpose="qa").events()
        self.assertEqual(next(events), ("text", "一"))
        events.close()
        self.assertEqual(self.rows[-1]["status"], "aborted")
        self.reply = lambda request: httpx.Response(200, headers=HEADERS, content=sse(
            delta(content="一"), {"error": {"message": "上游断了"}}))
        with self.assertRaises(llm.LLMGatewayError):
            list(llm.chat_stream([{"role": "user", "content": "问"}], route="demo", purpose="qa"))
        self.assertEqual(self.rows[-1]["status"], "gateway_error")
        self.assertEqual(len(self.rows), 2)


    def test_sse_wraps_a_stream_for_the_browser(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        usage = {"prompt_tokens": 5, "completion_tokens": 2, "cost": 0.00001}
        self.reply = lambda request: httpx.Response(200, headers=HEADERS, content=sse(
            delta(reasoning_content="想"), delta(content="答"), {"choices": [], "usage": usage}))
        app = FastAPI()

        @app.post("/ask")
        def ask():
            running = llm.chat_stream([{"role": "user", "content": "问"}], route="demo", purpose="qa")
            return llm.sse(running, done=lambda result: {"answer_chars": len(result.text)})

        response = TestClient(app).post("/ask")
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
        self.assertEqual(events[:2], [{"type": "reasoning", "text": "想"}, {"type": "text", "text": "答"}])
        self.assertEqual((events[2]["type"], events[2]["model"], events[2]["answer_chars"]),
                         ("done", "dashscope/demo-plus", 1))
        self.assertEqual(events[2]["usage"]["cost_usd"], "0.00001")
        self.reply = lambda request: httpx.Response(429, json={"error": {"message": "Rate limit"}})
        events = [json.loads(line[5:]) for line in TestClient(app).post("/ask").text.splitlines()
                  if line.startswith("data:")]
        self.assertEqual(events, [{"type": "error", "detail": "模型网关限流或预算已用尽", "status": 429}])


class RecordTests(unittest.TestCase):
    def test_failed_bookkeeping_never_breaks_the_call(self):
        handler = httpx.MockTransport(lambda request: httpx.Response(200, headers=HEADERS, json=completion("好")))
        env = {"LITELLM_API_KEY": "sk-test", "LITELLM_BASE_URL": "http://gateway.invalid/v1",
               "DATABASE_URL": "postgresql://nobody@127.0.0.1:1/none"}
        with patch.dict(os.environ, env), patch.object(llm, "TRANSPORT", handler), \
                patch.object(llm.db, "connect", side_effect=RuntimeError("库不在")) as connect, \
                self.assertLogs(llm.log, "WARNING"):
            result = llm.chat([{"role": "user", "content": "问"}], route="demo", purpose="qa")
        self.assertEqual(result.text, "好")
        connect.assert_called_once()

    def test_cost_prefers_positive_value_and_trims_float_noise(self):
        self.assertEqual(llm._decimal("0.0", 0.0001436), Decimal("0.0001436"))
        self.assertEqual(llm._decimal("0.0017875999999999999"), Decimal("0.0017876"))
        self.assertEqual(llm._decimal("0.0", None), Decimal(0))
        self.assertIsNone(llm._decimal(None, "abc"))
