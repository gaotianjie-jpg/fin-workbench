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


class LLMBase(unittest.TestCase):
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


class LLMTests(LLMBase):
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
        # 纯工具调用没有回答正文，首字延迟记空。
        self.assertIsNone(result.ttft_ms)
        self.assertIsNone(self.rows[-1]["ttft_ms"])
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


ASK = [{"role": "user", "content": "问"}]


class ReviewRegressionTests(LLMBase):
    """审查第 6、7、8 条：流有没有正常结束、失败怎么记、模型和延迟记得对不对。"""

    def stream_reply(self, *chunks, done=True, headers=HEADERS):
        body = "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks)
        body += "data: [DONE]\n\n" if done else ""
        self.reply = lambda request: httpx.Response(200, headers=headers, content=body.encode())

    def test_error_frame_records_its_own_bill(self):
        usage = {"prompt_tokens": 3, "completion_tokens": 2, "cost": 0.11}
        self.stream_reply({"error": {"code": 429}, "usage": usage})
        with self.assertRaises(llm.LLMRateLimited):
            llm.chat(ASK, route="demo", purpose="qa", stream=True)
        (row,) = self.rows
        self.assertEqual([row[k] for k in ("status", "input_tokens", "output_tokens", "cost_usd")],
                         ["rate_limited", 3, 2, Decimal("0.11")])

    def test_interrupted_transport_preserves_partial_bill_and_announces_incomplete(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        class Broken(httpx.SyncByteStream):
            def __iter__(self):
                chunk = {**delta(content="半句"), "usage": {"cost": 0.11}}
                yield f"data: {json.dumps(chunk)}\n\n".encode()
                raise httpx.RemoteProtocolError("transfer interrupted")

        self.reply = lambda request: httpx.Response(200, stream=Broken())
        with self.assertRaises(llm.LLMIncomplete):
            llm.chat(ASK, route="demo", purpose="qa", stream=True)
        (row,) = self.rows
        self.assertEqual((row["status"], row["cost_usd"]), ("incomplete", Decimal("0.11")))
        app = FastAPI()

        @app.get("/ask")
        def ask():
            return llm.sse(llm.chat_stream(ASK, route="demo", purpose="qa"))

        lines = TestClient(app).get("/ask").text.strip().split("\n\n")
        self.assertEqual(json.loads(lines[-1][5:])["incomplete"], True)

    def test_nonstream_body_cut_after_200_has_incomplete_status_and_header_bill(self):
        class Broken(httpx.SyncByteStream):
            def __iter__(self):
                yield b'{"choices":['
                raise httpx.ReadError("connection reset")

        self.reply = lambda r: httpx.Response(200, headers=HEADERS, stream=Broken())
        with self.assertRaises(llm.LLMIncomplete):
            llm.chat(ASK, route="demo", purpose="qa")
        (row,) = self.rows
        self.assertEqual((row["status"], row["cost_usd"]), ("incomplete", Decimal("0.00001546")))

    def test_invalid_numeric_fields_in_either_mode_record_exactly_one_failure(self):
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens", "cost"):
            invalid = [{}, [], True, -1, 10**30, "1e25", "1"]
            if key != "cost":
                invalid.append(1.25)
            for value in invalid:
                usage = ({"completion_tokens_details": {key: value}} if key == "reasoning_tokens"
                         else {key: value})
                for stream in (False, True):
                    with self.subTest(key=key, value=value, stream=stream):
                        if stream:
                            self.stream_reply(delta(content="答"), {"usage": usage})
                        else:
                            self.reply = lambda r, u=usage: httpx.Response(200, json=completion("答", u))
                        before = len(self.rows)
                        with self.assertRaises(llm.LLMBadResponse):
                            llm.chat(ASK, route="demo", purpose="qa", stream=stream)
                        self.assertEqual([r["status"] for r in self.rows[before:]], ["bad_response"])

    def test_malformed_intermediate_bill_cannot_be_hidden_by_later_usage_or_abandonment(self):
        self.stream_reply({**delta(content="答"), "usage": {"cost": "1"}},
                          {"usage": {"cost": 0.1}})
        events = llm.chat_stream(ASK, route="demo", purpose="qa").events()
        with self.assertRaises(llm.LLMBadResponse):
            next(events)
        (row,) = self.rows
        self.assertEqual(row["status"], "bad_response")

    def test_invalid_cost_header_keeps_valid_body_token_counts(self):
        self.reply = lambda r: httpx.Response(200, headers={"x-litellm-response-cost": "9e50"},
                                              json=completion("答", {"prompt_tokens": 3}))
        with self.assertRaises(llm.LLMBadResponse):
            llm.chat(ASK, route="demo", purpose="qa")
        (row,) = self.rows
        self.assertEqual((row["status"], row["input_tokens"], row["cost_usd"]), ("bad_response", 3, None))

    def test_clean_model_metadata_messages_and_stream_text(self):
        envelope = completion("半\ud800句\x00", reasoning_content="思\udfff考")
        envelope["model"] = "名\udfff字\x00"
        self.reply = lambda r: httpx.Response(200, content=json.dumps(envelope))
        answer = llm.chat(ASK, route="demo", purpose="qa")
        self.assertEqual((answer.text, answer.reasoning, answer.model, self.rows[-1]["model"]),
                         ("半�句�", "思�考", "名�字�", "名�字�"))
        chunk = delta(content="半\ud800句\x00", reasoning_content="思\udfff考")
        self.reply = lambda r: httpx.Response(200, content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")
        running = llm.chat_stream(ASK, route="demo", purpose="qa")
        self.assertEqual(list(running.events()), [("reasoning", "思�考"), ("text", "半�句�")])

    def test_deep_json_output_records_bad_response_without_recursion_error(self):
        self.reply = lambda r: httpx.Response(200, json=completion("[" * 12_000 + "]" * 12_000))
        with self.assertRaises(llm.LLMBadResponse):
            llm.chat(ASK, route="demo", purpose="qa", json_mode=True)
        (row,) = self.rows
        self.assertEqual(row["status"], "bad_response")

    def test_first_text_is_timed_when_chunk_arrives_before_consumer_resumes(self):
        self.stream_reply(delta(reasoning_content="想", content="答"))
        clock = 1000
        with patch.object(llm._Call, "elapsed_ms", lambda call: clock):
            running = llm.chat_stream(ASK, route="demo", purpose="qa")
            events = running.events()
            self.assertEqual(next(events), ("reasoning", "想"))
            clock += 130
            self.assertEqual(list(events), [("text", "答")])
        self.assertEqual(running.result.ttft_ms, 1000)

    def test_done_without_answer_tool_or_usage_is_bad_response(self):
        empty = ((), (delta(role="assistant"),), ({"usage": {}},),
                 ({"usage": {"completion_tokens_details": {}}},), ({"usage": {"provider": "demo"}},))
        for chunks in empty:
            self.stream_reply(*chunks)
            with self.assertRaises(llm.LLMBadResponse):
                llm.chat(ASK, route="demo", purpose="qa", stream=True)
        self.assertEqual([row["status"] for row in self.rows], ["bad_response"] * len(empty))
        self.stream_reply({"usage": {"prompt_tokens": 0}})
        self.assertEqual(llm.chat(ASK, route="demo", purpose="qa", stream=True).input_tokens, 0)

    def test_cost_source_depends_on_mode_including_real_zero(self):
        for stream, header, bill, expected in (
            (False, "0.02", 0.11, Decimal("0.02")), (False, "0", 0.11, Decimal(0)),
            (False, None, 0.11, Decimal("0.11")), (True, "0", None, None),
            (True, "0.02", 0, Decimal(0)), (True, None, 0.11, Decimal("0.11")),
        ):
            with self.subTest(stream=stream, header=header, bill=bill):
                headers = {} if header is None else {"x-litellm-response-cost": header}
                usage = {"completion_tokens": 2, "cost": bill}
                if stream:
                    self.stream_reply(delta(content="答"), {"usage": usage}, headers=headers)
                else:
                    self.reply = lambda r, h=headers, u=usage: httpx.Response(200, headers=h, json=completion("答", u))
                result = llm.chat(ASK, route="demo", purpose="qa", stream=stream)
                self.assertEqual((result.cost_usd, self.rows[-1]["cost_usd"]), (expected, expected))

    def test_malformed_nonstream_cost_header_fails_with_a_ledger_row(self):
        for raw in ("", "oops", "-0.2", "1e25", "NaN"):
            self.reply = lambda r, cost=raw: httpx.Response(200, headers={"x-litellm-response-cost": cost},
                                                  json=completion("答", {"cost": 0.1}))
            with self.subTest(raw=raw), self.assertRaises(llm.LLMBadResponse):
                llm.chat(ASK, route="demo", purpose="qa")
        self.assertEqual([row["status"] for row in self.rows], ["bad_response"] * 5)

    def test_stream_that_stops_without_an_end_marker_is_incomplete_not_ok(self):
        usage = {"prompt_tokens": 5, "completion_tokens": 6, "cost": 0.11}
        self.stream_reply(delta(content="半句"), {"choices": [], "usage": usage}, done=False)
        with self.assertRaises(llm.LLMIncomplete) as caught:
            llm.chat(ASK, route="demo", purpose="qa", stream=True)
        self.assertIsInstance(caught.exception, llm.LLMError)
        self.assertEqual(caught.exception.status_code, 502)
        (row,) = self.rows
        self.assertEqual((row["status"], row["output_tokens"], row["cost_usd"]), ("incomplete", 6, Decimal("0.11")))
        # 逐段读的调用方同样会在最后收到异常，而不是悄悄结束。
        running = llm.chat_stream(ASK, route="demo", purpose="qa")
        pieces = []
        with self.assertRaises(llm.LLMIncomplete):
            pieces.extend(running)
        self.assertEqual((pieces, running.result), (["半句"], None))

    def test_either_end_marker_counts_as_a_normal_finish(self):
        finish = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        for chunks, done in (((delta(content="好"), finish), False), ((delta(content="好"),), True)):
            with self.subTest(done=done):
                self.stream_reply(*chunks, done=done)
                self.assertEqual(llm.chat(ASK, route="demo", purpose="qa", stream=True).text, "好")
                self.assertEqual(self.rows[-1]["status"], "ok")

    def test_every_exit_path_books_the_usage_and_cost_already_received(self):
        usage = {"prompt_tokens": 5, "completion_tokens": 6, "cost": 0.11}
        with_usage = {**delta(content="一"), "usage": usage}
        self.stream_reply(with_usage, delta(content="二"))
        events = llm.chat_stream(ASK, route="demo", purpose="qa").events()
        next(events)
        events.close()
        self.assertEqual([self.rows[-1][key] for key in ("status", "output_tokens", "cost_usd")],
                         ["aborted", 6, Decimal("0.11")])
        self.stream_reply(with_usage, {"error": {"message": "上游断了"}})
        with self.assertRaises(llm.LLMGatewayError):
            list(llm.chat_stream(ASK, route="demo", purpose="qa"))
        self.assertEqual([self.rows[-1][key] for key in ("status", "output_tokens", "cost_usd")],
                         ["gateway_error", 6, Decimal("0.11")])
        self.stream_reply(with_usage, "不是对象")
        with self.assertRaises(llm.LLMBadResponse):
            list(llm.chat_stream(ASK, route="demo", purpose="qa"))
        self.assertEqual(self.rows[-1]["cost_usd"], Decimal("0.11"))
        # 流式费用只能来自已到达的账单，即便提前退出。
        self.stream_reply(delta(content="一"), delta(content="二"), headers={**HEADERS, "x-litellm-response-cost": "0.02"})
        events = llm.chat_stream(ASK, route="demo", purpose="qa").events()
        next(events)
        events.close()
        self.assertIsNone(self.rows[-1]["cost_usd"])
        self.assertEqual(len(self.rows), 4)

    def test_malformed_usage_is_one_bad_response_row_never_a_bare_exception(self):
        shapes = (
            {"prompt_tokens": 31, "completion_tokens": 23, "completion_tokens_details": "oops"},
            {"prompt_tokens": 31, "completion_tokens": 23, "completion_tokens_details": [1]},
            ["不是对象"], "23", 23,
        )
        for usage in shapes:
            with self.subTest(usage=usage, mode="非流式"):
                before = len(self.rows)
                envelope = completion("好")
                envelope["usage"] = usage
                self.reply = lambda request, envelope=envelope: httpx.Response(200, headers=HEADERS, json=envelope)
                with self.assertRaises(llm.LLMBadResponse):
                    llm.chat(ASK, route="demo", purpose="qa")
                self.assertEqual([row["status"] for row in self.rows[before:]], ["bad_response"])
                self.assertEqual(self.rows[-1]["cost_usd"], Decimal("0.00001546"))
            with self.subTest(usage=usage, mode="流式"):
                before = len(self.rows)
                self.stream_reply(delta(content="好"), {"choices": [], "usage": usage})
                with self.assertRaises(llm.LLMBadResponse):
                    llm.chat(ASK, route="demo", purpose="qa", stream=True)
                self.assertEqual([row["status"] for row in self.rows[before:]], ["bad_response"])
        row = self.rows[0]
        self.assertEqual((row["input_tokens"], row["output_tokens"], row["reasoning_tokens"]), (31, 23, None))

    def test_in_stream_errors_are_classified_like_http_status_codes(self):
        cases = (
            ({"message": "Rate limit reached", "code": "429"}, llm.LLMRateLimited),
            ({"message": "慢一点", "code": 429}, llm.LLMRateLimited),
            ({"message": "Budget has been exceeded", "type": "budget_exceeded", "code": "400"}, llm.LLMRateLimited),
            ({"message": "Invalid API key", "code": "401"}, llm.LLMNotConfigured),
            ({"message": "上游超时", "code": 504}, llm.LLMTimeout),
            ({"message": "炸了", "code": "500"}, llm.LLMGatewayError),
            ({"message": "没给错误码"}, llm.LLMGatewayError),
            ("只有一句话", llm.LLMGatewayError),
        )
        for error, expected in cases:
            with self.subTest(error=error):
                self.stream_reply(delta(content="一"), {"error": error})
                with self.assertRaises(expected):
                    llm.chat(ASK, route="demo", purpose="qa", stream=True)
                self.assertEqual(self.rows[-1]["status"], expected.status)
        self.assertEqual(len(self.rows), len(cases))

    def test_actual_model_falls_back_to_what_the_response_body_says(self):
        bare = {key: value for key, value in HEADERS.items() if key != "x-litellm-model-name"}
        self.stream_reply({**delta(content="好"), "model": "厂商/真实模型"}, headers=bare)
        result = llm.chat(ASK, route="demo", purpose="qa", stream=True)
        self.assertEqual((result.model, self.rows[-1]["model"]), ("厂商/真实模型", "厂商/真实模型"))
        self.stream_reply({**delta(content="好"), "model": "厂商/真实模型"})
        self.assertEqual(llm.chat(ASK, route="demo", purpose="qa", stream=True).model, "dashscope/demo-plus")
        self.stream_reply(delta(content="好"), headers=bare)
        self.assertIsNone(llm.chat(ASK, route="demo", purpose="qa", stream=True).model)
        self.reply = lambda request: httpx.Response(200, headers=bare, json=completion("好"))
        self.assertEqual(llm.chat(ASK, route="demo", purpose="qa").model, "demo")

    def test_extra_cannot_change_what_the_ledger_says_was_sent(self):
        for extra in ({"model": "别的模型"}, {"enable_thinking": True}, {"stream": True},
                      {"stream_options": {}}, {"messages": []}, {"top_p": 0.5, "model": "别的模型"}):
            for caller in (llm.chat, llm.chat_stream):
                with self.subTest(extra=extra, caller=caller.__name__), self.assertRaises(ValueError):
                    caller(ASK, route="demo", purpose="qa", extra=extra)
        self.assertEqual((self.requests, self.rows), ([], []))
        llm.chat(ASK, route="demo", purpose="qa", extra={"top_p": 0.5})
        self.assertEqual((self.body()["top_p"], self.body()["model"], self.body()["enable_thinking"]), (0.5, "demo", False))

    def test_reasoning_tokens_are_unknown_when_the_gateway_only_sends_the_thoughts(self):
        usage = {"prompt_tokens": 19, "completion_tokens": 75}
        self.reply = lambda request: httpx.Response(
            200, headers=HEADERS, json=completion("2", usage, reasoning_content="先想一想"))
        result = llm.chat(ASK, route="demo", purpose="qa", thinking=True)
        self.assertEqual((result.output_tokens, result.reasoning_tokens, self.rows[-1]["reasoning_tokens"]), (75, None, None))
        self.stream_reply(delta(reasoning_content="想"), delta(content="答"), {"choices": [], "usage": usage})
        result = llm.chat(ASK, route="demo", purpose="qa", thinking=True, stream=True)
        self.assertEqual((result.reasoning_tokens, self.rows[-1]["reasoning_tokens"]), (None, None))
        # 没有思考正文、也没有明细：就是没思考，记 0。
        self.reply = lambda request: httpx.Response(200, headers=HEADERS, json=completion("2", usage))
        self.assertEqual(llm.chat(ASK, route="demo", purpose="qa").reasoning_tokens, 0)

    def test_latency_clock_starts_when_the_request_is_sent_not_when_the_stream_is_created(self):
        import time

        self.stream_reply(delta(reasoning_content="想"), delta(content="答"),
                          {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2}})
        running = llm.chat_stream(ASK, route="demo", purpose="qa")
        time.sleep(0.25)
        self.assertEqual("".join(running), "答")
        self.assertLess(running.result.ttft_ms, 150)
        self.assertLess(running.result.total_ms, 200)
        self.assertEqual(self.rows[-1]["ttft_ms"], running.result.ttft_ms)
        # 只有思考、没有回答正文：没有首字。
        self.stream_reply(delta(reasoning_content="想"), {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2}})
        self.assertIsNone(llm.chat(ASK, route="demo", purpose="qa", stream=True).ttft_ms)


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
